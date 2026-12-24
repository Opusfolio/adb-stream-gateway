import argparse
import os
import signal
import socket
import sys
import time
from contextlib import ExitStack
from multiprocessing.connection import wait
from pathlib import Path

from . import cache, config
from .manager import Session, log, parse, snapshot


def bind(stack, root, name, group):
    import grp

    path = root / name
    path.unlink(missing_ok=True)
    sock = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
    sock.bind(str(path))
    stack.callback(path.unlink, missing_ok=True)
    os.chown(path, -1, grp.getgrnam(group).gr_gid)
    path.chmod(0o660)
    sock.setblocking(False)
    return sock


def loop(root, sessions, sockets, wake, limit):
    shutdown = False
    updated = 0
    while True:
        now = time.monotonic()
        active = sum(s.process is not None for s in sessions.values())
        watch = {wake: ("quit", None)}
        if not shutdown:
            watch.update({sock: ("request", admin) for sock, admin in sockets.items()})
        delay = None
        for s in sessions.values():
            existed = s.process is not None
            s.tick(now, active < limit)
            if s.process:
                active += not existed
                watch[s.process.sentinel] = ("exit", s)
                if s.pipe:
                    watch[s.pipe] = ("data", s)
            if s.state != "sleeping":
                delay = min(1, delay if delay is not None else 1)
                if s.state != "stopping":
                    delay = min(delay, max(0, s.expiry - now))
                    if s.retry > now and not s.process:
                        delay = min(delay, s.retry - now)
        if delay is None or now - updated >= 1:
            snapshot(root, sessions)
            updated = now
        if shutdown and not active:
            return
        for item in wait(watch, timeout=delay):
            now = time.monotonic()
            kind, obj = watch[item]
            if kind == "quit":
                wake.recv(4096)
                shutdown = True
                for s in sessions.values():
                    if s.state != "sleeping":
                        s.command({"op": "sleep"}, now)
            elif kind == "request" and not shutdown:
                for _ in range(32):
                    try:
                        raw = item.recv(1025)
                    except BlockingIOError:
                        break
                    msg = parse(raw, obj, sessions)
                    if msg:
                        s = sessions[msg["device"]]
                        old = s.state
                        s.command(msg, now)
                        if old != s.state:
                            updated = 0
            elif kind == "data" and obj.pipe is item:
                old = obj.state
                obj.receive(now)
                if old != obj.state:
                    updated = 0
            elif kind == "exit":
                obj.reap(now)
                updated = 0


def serve(cfg, devices):
    import fcntl

    os.umask(0o027)
    rt = cfg["runtime"]
    root, frames = Path(rt["runtime_root"]), Path(rt["cache_root"])
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    frames.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        lock = stack.enter_context((root / "daemon.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sessions = {k: Session(cfg, k, d) for k, d in devices.items()}
        for folder in frames.iterdir():
            if (
                len(folder.name) == 64
                and all(c in "0123456789abcdef" for c in folder.name)
                and folder.is_dir()
                and not folder.is_symlink()
            ):
                cache.clear(folder)
        if any((root / "sessions").iterdir()):
            from . import video

            for s in sessions.values():
                try:
                    video.cleanup(cfg, s.d, s.key)
                except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
                    log("cleanup_deferred", s.key, error=type(exc).__name__)
        wake, tx = socket.socketpair()
        stack.callback(wake.close)
        stack.callback(tx.close)
        tx.setblocking(False)
        old = signal.set_wakeup_fd(tx.fileno())
        stack.callback(signal.set_wakeup_fd, old)
        for sig in (signal.SIGTERM, signal.SIGINT):
            stack.callback(signal.signal, sig, signal.signal(sig, lambda *_: None))
        control = bind(stack, root, "control.sock", "adb-stream-read")
        admin = bind(stack, root, "admin.sock", "adb-stream-admin")
        log("ready", devices=len(devices))
        try:
            loop(
                root,
                sessions,
                {control: False, admin: True},
                wake,
                rt["max_active_devices"],
            )
        finally:
            for s in sessions.values():
                if s.process:
                    s.process.terminate()
            deadline = time.monotonic() + 18
            for s in sessions.values():
                if s.process:
                    s.process.join(max(0, deadline - time.monotonic()))
                    if s.process.is_alive():
                        s.process.kill()
                    s.reap(time.monotonic())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="/etc/adb-stream-gateway/config.json")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        cfg, devices = config.load(args.config)
        if args.check:
            from . import policy

            for d in devices.values():
                policy.build(d)
            print("OK:", len(devices), "enabled devices")
            return 0
        serve(cfg, devices)
        return 0
    except Exception as exc:  # noqa: BLE001 - sanitize startup errors in the journal
        log("startup_or_runtime_failure", error=type(exc).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
