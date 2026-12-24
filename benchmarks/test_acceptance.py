"""Offline tests only: no real ADB, /etc, systemd or device access."""

import json
import unittest
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import benchmark_quality as quality
import cv2
import numpy as np
from benchmark_idle import check_started, resources
from benchmark_screenshot import summary
from gateway import Gateway, decode


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.image = np.random.default_rng(1).integers(
            0, 256, (32, 48, 3), dtype=np.uint8
        )
        self.png = cv2.imencode(".png", self.image)[1].tobytes()
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.cfg = self.root / "config.json"
        self.original = b'{"devices":[{"serial":"a","enabled":true},{"serial":"b"}]}\n'
        self.cfg.write_bytes(self.original)

    def test_png(self):
        np.testing.assert_array_equal(self.image, decode(self.png))
        for raw in (self.png[:-1], b"log" + self.png, self.png * 2):
            with self.assertRaises(ValueError):
                decode(raw)

    def test_statistics(self):
        stats = summary([3, 1, 2], 5, 4)
        self.assertEqual(stats["command_success_rate"], 0.8)
        self.assertEqual(stats["valid_png_rate"], 0.6)
        self.assertEqual(stats["p50_ms"], 2)
        self.assertNotIn("mean_ms", summary([], 1, 0))

    def test_quality(self):
        template = self.image[4:16, 7:19]
        metrics = quality.compare(self.image, self.image, {"icon": template}, 0.9)
        self.assertEqual(metrics["templates"]["icon"]["native_xy"], [7, 4])
        self.assertAlmostEqual(metrics["ssim_gray"], 1, places=5)
        self.assertIsNone(metrics["psnr_db"])
        altered = self.image.copy()
        altered[4:16, 7:19] = 0
        metrics = quality.compare(self.image, altered, {"icon": template}, 0.9)
        self.assertLess(metrics["ssim_gray"], 1)
        self.assertEqual(metrics["fixed_roi_score_pass_rate"], 0)
        self.assertGreater(metrics["templates"]["icon"]["drop"], 0)
        json.dumps(metrics, allow_nan=False)

    def test_dry_run(self):
        (self.root / "icon.png").write_bytes(self.png)
        with (
            patch(
                "sys.argv", ["quality", "-s", "offline", "--templates", str(self.root)]
            ),
            patch.object(quality, "run") as run,
            patch.object(quality, "emit") as emit,
            patch.object(quality, "transaction") as change,
        ):
            quality.main()
            self.assertEqual(len(emit.call_args.kwargs["profiles"]), 45)
            run.assert_not_called()
            change.assert_not_called()

    def test_rollback_after_restart_failure(self):
        reload_service = Mock(side_effect=[RuntimeError("test"), None])
        with (
            self.assertRaisesRegex(RuntimeError, "test"),
            quality.transaction(self.cfg, "a", reload_service) as apply,
        ):
            apply({"max_fps": 20})
        self.assertEqual(self.cfg.read_bytes(), self.original)
        self.assertEqual(reload_service.call_count, 2)
        self.assertEqual(list(self.root.iterdir()), [self.cfg])

    def test_rollback_interrupt(self):
        with (
            self.assertRaises(KeyboardInterrupt),
            quality.transaction(self.cfg, "a", Mock()) as apply,
        ):
            apply({"max_fps": 20})
            records = json.loads(self.cfg.read_bytes())["devices"]
            self.assertEqual(records[0]["max_fps"], 20)
            self.assertEqual(records[1], {"serial": "b"})
            raise KeyboardInterrupt
        self.assertEqual(self.cfg.read_bytes(), self.original)

    def test_concurrent_edit_preserved(self):
        with (
            self.assertRaisesRegex(RuntimeError, "concurrent edit"),
            quality.transaction(self.cfg, "a", Mock()) as apply,
        ):
            apply({"max_fps": 10})
            self.cfg.write_bytes(b"external edit")
        self.assertEqual(self.cfg.read_bytes(), b"external edit")
        self.assertEqual(
            (self.root / "config.json.before-benchmark").read_bytes(), self.original
        )

    def test_idle_resource_delta(self):
        gateway = Mock(args=Namespace(serial="a"))
        gateway.adb.side_effect = [
            b"a tcp:5 localabstract:scrcpy_12345678\n",
            b"PID ARGS\n23 asg-0123456789abcdef01234567\n",
        ]
        active = resources(gateway)
        check_started(gateway, (set(), set()), active)
        with self.assertRaises(RuntimeError):
            check_started(gateway, active, active)

    def test_counters(self):
        gateway = Gateway(Namespace(serial="a"))
        before = {"daemon_pid": 42, "hits": 4, "fallbacks": 1}
        gateway.status = Mock(return_value=dict(before, hits=5, fallbacks=2))
        self.assertEqual(gateway.counters(before, 2), {"hits": 1, "fallbacks": 1})
        with self.assertRaises(RuntimeError):
            gateway.counters(before, 1)


if __name__ == "__main__":
    unittest.main()
