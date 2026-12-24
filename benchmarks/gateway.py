"""Shared real-device probes. Never log command lines or screenshot bytes."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import cv2
import numpy as np


def parser(description):
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--serial", "-s", required=True)
    p.add_argument("--native-adb", default="/usr/bin/adb")
    p.add_argument("--gateway-adb", default="/usr/local/bin/adb-stream")
    p.add_argument("--ctl", default="/usr/local/bin/asgctl")
    return p


def positive(value):
    if int(value) < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return int(value)


def emit(**fields):
    print(json.dumps(fields, allow_nan=False), flush=True)


def run(*args):
    try:
        p = subprocess.run(
            args, stdin=subprocess.DEVNULL, capture_output=True, timeout=45, check=False
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{args[0]} timed out") from None
    if p.returncode:
        raise RuntimeError(f"{args[0]} exited {p.returncode}")
    return p.stdout


def decode(data):
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or not data.endswith(
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    ):
        raise ValueError("missing PNG signature or terminator")
    pos = 8
    while pos < len(data):
        end = pos + 12 + int.from_bytes(data[pos : pos + 4], "big")
        if end > len(data) or (data[pos + 4 : pos + 8] == b"IEND" and end != len(data)):
            raise ValueError("truncated or concatenated PNG")
        pos = end
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("undecodable PNG")
    return image


def wait_for(probe, timeout=30):
    deadline = time.monotonic() + timeout
    while True:
        result = probe()
        if result:
            return result
        if time.monotonic() >= deadline:
            raise RuntimeError("timed out waiting for " + probe.__name__)
        time.sleep(0.15)


def cpu_ticks(pid):
    # /proc/<pid>/stat: field 2 (comm) may itself contain spaces or parentheses.
    fields = Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12]), int(fields[19])


def usage(pid, start, seconds):
    ticks, birth = cpu_ticks(pid)
    if start[1] != birth:
        raise RuntimeError("PID reused during CPU measurement")
    return 100 * (ticks - start[0]) / os.sysconf("SC_CLK_TCK") / seconds


class Gateway:
    def __init__(self, args):
        self.args = args
        identity = os.environ.get("ADB_SERVER_SOCKET", "") + "\0" + args.serial
        self.key = hashlib.sha256(identity.encode()).hexdigest()

    def adb(self, *args, stream=False):
        binary = self.args.gateway_adb if stream else self.args.native_adb
        return run(binary, "-s", self.args.serial, *args)

    def capture(self, stream=True):
        t = time.perf_counter()
        raw = self.adb("exec-out", "screencap", "-p", stream=stream)
        elapsed = (time.perf_counter() - t) * 1000
        return elapsed, decode(raw)

    def status(self, exclusive=False):
        info = json.loads(run(self.args.ctl, "status"))
        if exclusive and any(
            d["state"] != "sleeping" or d["worker_pid"]
            for d in info["devices"].values()
        ):
            raise RuntimeError(
                "all sessions must be sleeping; use an isolated test host"
            )
        if self.key not in info["devices"]:
            raise RuntimeError(
                "target not listed; check allowlist and ADB_SERVER_SOCKET"
            )
        return dict(info["devices"][self.key], daemon_pid=info["pid"])

    def control(self, op):
        run(self.args.ctl, op, "-s", self.args.serial)

    def streaming(self):
        d = self.status()
        return (
            d
            if d["state"] == "streaming" and d["worker_pid"] and d["frame_id"]
            else None
        )

    def sleeping(self):
        d = self.status()
        return d if d["state"] == "sleeping" and not d["worker_pid"] else None

    def stop(self):
        self.control("sleep")
        return wait_for(self.sleeping)

    @contextmanager
    def session(self, wake=True):
        if not self.sleeping():
            raise RuntimeError("target must be sleeping before the test")
        try:
            if wake:
                self.control("wake")
                wait_for(self.streaming)
            yield
        finally:
            self.stop()

    def counters(self, before, count):
        def screenshot_accounting():
            after = self.status()
            if before["daemon_pid"] != after["daemon_pid"]:
                raise RuntimeError("daemon changed during measurement")
            hits = after["hits"] - before["hits"]
            fallback = after["fallbacks"] - before["fallbacks"]
            if min(hits, fallback) < 0 or hits + fallback > count:
                raise RuntimeError("unexpected counters; isolate the test client")
            if hits + fallback == count:
                return {"hits": hits, "fallbacks": fallback}

        return wait_for(screenshot_accounting, 5)


def cli(main):
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, cv2.error) as exc:
        sys.exit(f"benchmark failed: {exc}")
