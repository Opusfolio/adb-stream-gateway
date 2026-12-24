"""One real child process per fake device; no adb server, no shell commands."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from asg import cache, config, manager, worker


class StaticVideo:
    @staticmethod
    def stream(cfg, device, key, stop, callback):
        import numpy as np

        callback(np.full((12, 20, 3), device["color"], np.uint8), 100)
        stop.wait(0.8)
        callback(None, -1)


def fake_child(cfg, d, key, pipe):
    worker.run(cfg, d, key, pipe, StaticVideo)


class Spawn(unittest.TestCase):
    def test_parallel_workers(self):
        path = Path(__file__).resolve().parents[1] / "config/gateway.example.json"
        with patch.dict(os.environ, {}, clear=True):
            cfg, devices = config.load(path)
        d = next(iter(devices.values()))
        sessions = []
        with tempfile.TemporaryDirectory() as root:
            cfg["runtime"]["cache_root"] = root
            try:
                with patch.object(worker, "run", fake_child):
                    for n in (0, 255):
                        key = config.device_key("", str(n))
                        s = manager.Session(
                            cfg, key, d | {"serial": str(n), "color": n}
                        )
                        sessions.append(s)
                        s.command({"op": "wake"}, time.monotonic())
                        s.tick(time.monotonic(), True)
                images = []
                for s in sessions:
                    self.assertTrue(s.pipe.poll(15))
                    s.receive(time.monotonic())
                    self.assertEqual(s.state, "streaming")
                    data = cache.preview(s.folder)
                    self.assertIsNotNone(data)
                    images.append(data)
                self.assertNotEqual(images[0], images[1])
                self.assertNotEqual(sessions[0].process.pid, sessions[1].process.pid)
                for s in sessions:
                    s.process.join(10)
                    self.assertEqual(s.process.exitcode, 0)
                    s.reap(time.monotonic())
                    self.assertEqual(s.state, "backoff")
                    self.assertIsNone(cache.preview(s.folder))
            finally:
                for s in sessions:
                    if s.process:
                        s.process.kill()
                        s.reap(time.monotonic())
