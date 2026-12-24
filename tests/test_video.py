import hashlib
import json
import os
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import Mock, patch

from asg import video
from asg._scrcpy import SHA256, VERSION, Session

KEY = "a" * 64
HEADER = struct.pack(">4sII", b"h264", 32, 32)


def packet(flags, data):
    return struct.pack(">QI", flags, len(data)) + data


def encoded(values):
    import av
    import numpy as np

    codec = av.CodecContext.create("libx264", "w")
    codec.width = codec.height = 32
    codec.pix_fmt = "yuv420p"
    codec.time_base = Fraction(1, 30)
    codec.options = {"tune": "zerolatency", "preset": "ultrafast"}
    codec.flags |= av.codec.context.Flags.global_header
    packets = []
    for i, value in enumerate(values):
        image = np.full((32, 32, 3), value, dtype=np.uint8)
        frame = av.VideoFrame.from_ndarray(image, format="bgr24")
        frame.pts = i
        (data,) = codec.encode(frame)
        packets.append(packet(1 << 62 if not i else i, bytes(data)))
    return packet(1 << 63, codec.extradata), packets


class VideoTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.session = Mock()
        self.session.start.return_value = ("127.0.0.1", 12345)
        self.session.run.return_value = "asg"
        self.tx, self.rx = socket.socketpair()
        self.addCleanup(self.tx.close)
        self.addCleanup(self.rx.close)

    def run_stream(self, callback, timeout=2):
        with (
            patch.object(video, "Session", return_value=self.session),
            patch.object(socket, "create_connection", return_value=self.rx),
        ):
            video.stream({}, {"startup_timeout_sec": timeout}, KEY, self.stop, callback)

    def test_one_frame_is_delivered_without_next_packet_then_idle_heartbeat(self):
        config, frames = encoded([127])
        data = b"\0" + HEADER + config + frames[0]
        self.tx.sendall(data)
        events = []

        def consume(image, total):
            events.append((image, total))
            if len(events) == 2:
                self.stop.set()

        with patch.object(video, "_PROBE_INTERVAL", 0.4):
            self.run_stream(consume)
        self.assertEqual(events[0][0].shape, (32, 32, 3))
        self.assertAlmostEqual(events[0][0].mean(), 127, delta=4)
        self.assertEqual(events[0][1], len(data))
        self.assertEqual(events[1], (None, len(data)))
        self.assertEqual(events[2], (None, -1))
        self.session.run.assert_called_with("shell", "-T", "echo asg")
        self.assertEqual(self.session.cleanup.call_count, 2)

    def test_slow_callback_skips_intermediate_decoded_frames(self):
        config, frames = encoded([0, 50, 100, 150, 200])
        self.tx.sendall(b"\0" + HEADER + config + frames[0])
        events = []

        def consume(image, total):
            if total < 0:
                return
            events.append(image.mean())
            if len(events) == 1:
                self.tx.sendall(b"".join(frames[1:]))
                time.sleep(0.2)
            else:
                self.stop.set()

        self.run_stream(consume)
        self.assertAlmostEqual(events[0], 0, delta=4)
        self.assertAlmostEqual(events[1], 200, delta=4)

    def test_fragmented_receive_and_counter(self):
        reader = video._Reader(self.rx)
        self.tx.sendall(HEADER)
        with patch.object(reader, "sock") as sock:
            sock.recv_into.side_effect = lambda b: self.rx.recv_into(b, 1)
            self.assertEqual(reader.read_exact(12), HEADER)
        self.assertEqual(reader.received, 13)

    def test_early_adb_accept_then_server_ready(self):
        early = Mock()
        early.recv.return_value = b""
        self.tx.sendall(b"\0")
        with patch.object(socket, "create_connection", side_effect=[early, self.rx]):
            sock = video._connect(
                self.session, ("localhost", 1), time.monotonic() + 2, self.stop
            )
        early.close.assert_called_once()
        self.assertIs(sock, self.rx)

    def test_bad_dummy(self):
        self.tx.sendall(b"!")
        with self.assertRaisesRegex(ValueError, "handshake"):
            self.run_stream(Mock())
        self.assertEqual(self.session.cleanup.call_count, 2)

    def test_codec_packet_limits_and_eof(self):
        for data, error in [
            (b"av01" + HEADER[4:], ValueError),
            (HEADER + struct.pack(">QI", 0, 1 << 30), ValueError),
            (HEADER + packet(0, b""), ValueError),
            (HEADER + packet(0, b"ab")[:-1], EOFError),
        ]:
            with self.subTest(data=data):
                tx, rx = socket.socketpair()
                with tx, rx:
                    tx.sendall(data)
                    tx.shutdown(socket.SHUT_WR)
                    with self.assertRaises(error):
                        video._Reader(rx).decode()

    def test_callback_failure_tears_down_reader(self):
        config, frames = encoded([50])
        self.tx.sendall(b"\0" + HEADER + config + frames[0])
        with self.assertRaisesRegex(RuntimeError, "publish"):
            self.run_stream(Mock(side_effect=RuntimeError("publish")))
        self.assertEqual(self.rx.fileno(), -1)
        self.assertEqual(self.session.cleanup.call_count, 2)

    def test_stalled_first_frame(self):
        self.tx.sendall(b"\0" + HEADER)
        with self.assertRaisesRegex(TimeoutError, "first frame"):
            self.run_stream(Mock(), timeout=0.1)

    def test_static_probe_failure_signals_reconnect(self):
        config, frames = encoded([60])
        self.tx.sendall(b"\0" + HEADER + config + frames[0])
        self.session.run.return_value = ""
        with (
            patch.object(video, "_PROBE_INTERVAL", 0.1),
            self.assertRaises(ConnectionError),
        ):
            self.run_stream(Mock())

    def test_already_stopping(self):
        self.stop.set()
        self.run_stream(Mock())
        self.session.start.assert_not_called()


class SessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "sessions").mkdir()
        server = root / "server"
        server.write_bytes(b"test")
        self.cfg = {
            "runtime": {"runtime_root": str(root)},
            "adb": {
                "binary": "/usr/bin/adb",
                "server_socket": "tcp:my-adb:5555",
                "forward_host": "my-adb",
                "command_timeout_sec": 5,
            },
            "scrcpy": {
                "remote_directory": "/data/local/tmp",
                "version": VERSION,
                "server_path": str(server),
            },
        }
        self.device = {
            "serial": "device:42",
            "max_fps": 15,
            "video_bit_rate": 8000000,
            "max_size": 0,
            "keyframe_interval_sec": 1,
            "video_encoder": "c2.android.avc.encoder",
        }
        self.session = Session(self.cfg, self.device, KEY)
        self.record = {
            "scope": self.session.scope,
            "nonce": "1" * 24,
            "scid": "1a2b3456",
            "port": 12345,
        }
        self.session.bind(self.record)

    def test_pinned_server_and_digest(self):
        self.assertEqual(VERSION, "3.3.3")
        script = (Path(__file__).parents[1] / "scripts" / "fetch-scrcpy.sh").read_text()
        self.assertIn("sha256=" + SHA256, script)
        self.assertIn("version=" + VERSION, script)
        with self.assertRaises(ValueError):
            self.session.start()
        self.assertFalse(self.session.journal.exists())

    def test_start_and_owned_cleanup(self):
        commands = []

        def adb(argv, **kwargs):
            self.assertEqual(argv[:3], ["/usr/bin/adb", "-s", "device:42"])
            self.assertEqual(kwargs["env"]["ADB_SERVER_SOCKET"], "tcp:my-adb:5555")
            self.assertEqual(kwargs["timeout"], 5)
            commands.append(argv[3:])
            reply = ""
            if argv[3:5] == ["forward", "tcp:0"]:
                self.assertIsNone(json.loads(self.session.journal.read_text())["port"])
                reply = "12345\n"
            if argv[3:] == ["forward", "--list"]:
                reply = "device:42 tcp:12345 " + self.session.remote
            return subprocess.CompletedProcess(argv, 0, reply.encode())

        with (
            patch("asg._scrcpy.SHA256", hashlib.sha256(b"test").hexdigest()),
            patch.object(subprocess, "run", side_effect=adb),
            patch.object(subprocess, "Popen") as child,
        ):
            self.assertEqual(self.session.start(), ("my-adb", 12345))
            command = child.call_args.args[0][-1]
            scid = self.session.record["scid"]
            self.assertRegex(scid, "^[0-7][a-f0-9]{7}$")
            self.assertEqual(commands[0][0], "push")
            self.assertEqual(
                commands[1], ["forward", "tcp:0", "localabstract:scrcpy_" + scid]
            )
            for arg in (
                "--nice-name=" + self.session.name,
                "scid=" + scid,
                "audio=false",
                "control=false",
                "video_encoder=c2.android.avc.encoder",
                "max_fps=15",
                "i-frame-interval:int=1",
                "video_bit_rate=8000000",
                "sha256sum",
            ):
                self.assertIn(arg, command)
            self.session.cleanup()
            child.return_value.terminate.assert_called_once()
            self.assertIn(["forward", "--remove", "tcp:12345"], commands)
            self.assertIn("/proc/$p/cmdline", commands[-1][-1])
            self.assertNotIn("pkill", commands[-1][-1])
            self.assertFalse(self.session.journal.exists())

    def test_crash_before_port_persisted(self):
        self.record["port"] = None
        self.session.save()
        rows = "device:42 tcp:30002 " + self.session.remote
        with patch.object(Session, "run", return_value=rows) as run:
            video.cleanup(self.cfg, self.device, KEY)
            run.assert_any_call("forward", "--remove", "tcp:30002")
        self.assertFalse(self.session.journal.exists())

    def test_never_remove_reused_port_other_device_or_other_owner(self):
        self.session.save()
        rows = (
            "device:42 tcp:12345 localabstract:maatouch\n"
            "device:43 tcp:12345 " + self.session.remote + "\n"
            "device:42 tcp:11111 " + self.session.remote
        )
        with patch.object(Session, "run", return_value=rows) as run:
            video.cleanup(self.cfg, self.device, KEY)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args.args[0], "shell")

    def test_offline_retains_journal_and_retries(self):
        self.session.save()
        with (
            patch.object(Session, "run", side_effect=TimeoutError),
            self.assertRaises(TimeoutError),
        ):
            video.cleanup(self.cfg, self.device, KEY)
        self.assertTrue(self.session.journal.exists())
        with patch.object(Session, "run", return_value=""):
            video.cleanup(self.cfg, self.device, KEY)
        self.assertFalse(self.session.journal.exists())

    def test_changed_server_scope_and_tampered_record_rejected(self):
        self.session.save()
        self.cfg["adb"]["server_socket"] = "inherit"
        with (
            patch.dict(os.environ, ADB_SERVER_SOCKET="tcp:other:5555"),
            self.assertRaises(ValueError),
        ):
            video.cleanup(self.cfg, self.device, KEY)
        with self.assertRaises(ValueError):
            self.session.bind(self.record | {"nonce": "foo; exit"})
        with self.assertRaises(ValueError):
            Session(self.cfg, self.device, "../foreign")

    def test_local_child_and_timeouts_redacted(self):
        self.session.process = Mock()
        self.session.process.poll.return_value = 1
        with self.assertRaises(ConnectionError):
            self.session.check()
        with patch.object(
            subprocess, "run", side_effect=subprocess.TimeoutExpired("private", 3)
        ):
            with self.assertRaises(TimeoutError) as failure:
                self.session.run("shell", "private")
            self.assertNotIn("private", str(failure.exception))
