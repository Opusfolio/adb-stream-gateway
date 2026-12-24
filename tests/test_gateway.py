import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np
from asg import cache, config, manager, policy, worker

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config/gateway.example.json"


class Gateway(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        with patch.dict(os.environ, {}, clear=True):
            self.cfg, devices = config.load(EXAMPLE)
        self.key, self.d = next(iter(devices.items()))
        self.cfg["runtime"].update(
            cache_root=str(self.root / "cache"), runtime_root=str(self.root)
        )
        self.s = manager.Session(self.cfg, self.key, self.d)
        self.img = np.zeros((32, 64, 3), np.uint8)
        self.img[5:10, 10:18] = [12, 98, 251]

    def test_config_scope(self):
        self.assertEqual(self.key, config.device_key("", self.d["serial"]))
        self.assertNotEqual(self.key, config.device_key("remote", self.d["serial"]))
        self.assertEqual(self.d["video_bit_rate"], 16000000)
        conf = json.loads(EXAMPLE.read_bytes())
        conf["devices"].append(conf["devices"][0])
        path = self.root / "bad.json"
        path.write_text(json.dumps(conf))
        with self.assertRaises(ValueError):
            config.load(path)

    def test_ipc_validation(self):
        def parse(op, admin=False, **extra):
            raw = json.dumps(dict(v=1, op=op, device=self.key, **extra)).encode()
            return manager.parse(raw, admin, {self.key})

        self.assertTrue(parse("wake"))
        self.assertTrue(parse("sleep", True))
        self.assertFalse(parse("restart"))
        self.assertFalse(parse("sleep"))
        self.assertFalse(parse("shell", True))
        self.assertFalse(parse("metric", reason="hit", elapsed_ms=float("nan")))
        for raw in [b"{", b"[]", b"{}", b"xff" * 400, b'{"v":1,"device":[]}']:
            self.assertIsNone(manager.parse(raw, False, {self.key}))

    def test_session_lifecycle(self):
        s = self.s
        s.command({"op": "wake"}, 1)
        s.tick(2, False)
        self.assertEqual(s.state, "pending")
        s.command({"op": "wake"}, 4)
        s.backoff(5)
        self.assertLess(s.retry, 6)
        s.command({"op": "wake"}, 6)
        self.assertEqual(s.state, "backoff")
        s.tick(96, True)
        self.assertEqual(s.state, "sleeping")
        s.command({"op": "wake"}, 100)
        s.state = "streaming"
        s.process = Mock()
        s.command({"op": "sleep"}, 101)
        s.process.terminate.assert_called_once()
        s.command({"op": "wake"}, 102)
        s.reap(103)
        self.assertEqual(s.state, "pending")
        self.assertEqual(s.expiry, 192)
        s.command({"op": "metric", "reason": "hit", "elapsed_ms": 20}, 104)
        s.command({"op": "metric", "reason": "cold_timeout", "elapsed_ms": 50}, 105)
        self.assertEqual(s.expiry, 192)
        manager.snapshot(self.root, {self.key: s})
        metrics = json.loads((self.root / "status.json").read_bytes())["metrics"][
            self.key
        ]
        self.assertEqual(
            (metrics["hits"], metrics["fallbacks"], metrics["avg_hit_ms"]), (1, 1, 20)
        )

    def test_template_trigger_does_not_modify_pixels(self):
        self.d["policy_root"] = str(self.root)
        cv2.imwrite(str(self.root / "icon.png"), self.img[5:10, 10:18])
        self.d["policy"] = {
            "enabled": True,
            "type": "template",
            "reference_size": [64, 32],
            "rules": [
                {"roi": [8, 4, 16, 10], "template": "icon.png", "threshold": 0.99}
            ],
        }
        test = policy.build(self.d)
        original = self.img.copy()
        self.assertTrue(test.native(self.img))
        self.assertFalse(test.native(np.zeros_like(self.img)))
        self.assertTrue(np.array_equal(original, self.img))
        pub = cache.Publisher(self.s.folder, 100000, test)
        pub.publish(self.img)
        self.assertTrue(
            json.loads((self.s.folder / "meta.json").read_bytes())["lossless_required"]
        )
        self.d["policy"]["rules"][0]["template"] = "../escape.png"
        with self.assertRaises(ValueError):
            policy.build(self.d)

    def test_atomic_preview_and_heartbeat(self):
        pub = cache.Publisher(self.s.folder, 100000, policy.Disabled())
        pub.publish(self.img)
        self.assertIsNone(cache.preview(self.s.folder))
        alive = self.s.folder / "alive"
        cache.write_json(
            alive, {"session_id": pub.session, "monotonic_ns": time.monotonic_ns()}
        )
        data = cache.preview(self.s.folder)
        self.assertTrue(
            np.array_equal(cv2.imdecode(np.frombuffer(data, np.uint8), 1), self.img)
        )
        pub.publish(255 - self.img)
        self.assertEqual(len(list(self.s.folder.glob("*.png"))), 1)
        self.assertNotEqual(cache.preview(self.s.folder), data)
        cache.write_json(
            alive, {"session_id": "wrong", "monotonic_ns": time.monotonic_ns()}
        )
        self.assertIsNone(cache.preview(self.s.folder))
        cache.write_json(
            alive,
            {
                "session_id": pub.session,
                "monotonic_ns": time.monotonic_ns() - 4000000000,
            },
        )
        self.assertIsNone(cache.preview(self.s.folder))
        pub.limit = 1
        with self.assertRaises(ValueError):
            pub.publish(self.img)
        cache.clear(self.s.folder)
        self.assertFalse(list(self.s.folder.iterdir()))

    def test_worker_with_fake_transport(self):
        s = self.s
        s.command({"op": "wake"}, time.monotonic())
        s.begin = time.monotonic()
        s.state = "starting"
        s.pipe = Mock()
        captured = []

        def send(msg):
            s.pipe.recv.return_value = msg
            s.receive(time.monotonic())

        def stream(cfg, d, key, stop, cb):
            cb(self.img, 120)
            captured.append(cache.preview(s.folder))
            cb(None, -1)
            captured.append(cache.preview(s.folder))

        tx = Mock()
        tx.send.side_effect = send
        with patch("signal.signal"):
            worker.run(self.cfg, self.d, self.key, tx, Mock(stream=stream))
        self.assertEqual(s.current, 120)
        self.assertTrue(captured[0].startswith(b"\x89PNG"))
        self.assertIsNone(captured[1])
        tx.close.assert_called_once()

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "Linux Unix datagram and CLOCK_MONOTONIC"
    )
    def test_go_client_reads_python_frame(self):
        # No device is required: a Python datagram endpoint substitutes for the manager.
        path = self.root / "config.json"
        path.write_text(json.dumps(self.cfg))
        binary = self.root / "adb-stream"
        subprocess.run(
            ["go", "build", "-o", str(binary), "./cmd/adb-stream"],
            cwd=ROOT / "client",
            check=True,
        )
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in (
                "ADB_SERVER_SOCKET",
                "ANDROID_ADB_SERVER_ADDRESS",
                "ANDROID_ADB_SERVER_PORT",
            )
        }
        env["ASG_CONFIG"] = str(path)
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.bind(str(self.root / "control.sock"))
            sock.settimeout(2)
            pub = cache.Publisher(self.s.folder, 100000, policy.Disabled())
            pub.publish(self.img)
            cache.write_json(
                self.s.folder / "alive",
                {"session_id": pub.session, "monotonic_ns": time.monotonic_ns()},
            )
            result = subprocess.run(
                [str(binary), "-s", self.d["serial"], "exec-out", "screencap", "-p"],
                env=env,
                capture_output=True,
                check=True,
                timeout=5,
            )
            self.assertEqual(result.stdout, cache.preview(self.s.folder))
            for op in ["wake", "metric"]:
                msg = manager.parse(sock.recv(1025), False, {self.key})
                self.assertEqual(msg["op"], op)


if __name__ == "__main__":
    unittest.main()
