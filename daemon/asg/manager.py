import json
import multiprocessing as mp
import os
import random
import sys
from pathlib import Path

from . import cache, worker


def log(event, key="", **values):
    print(
        json.dumps(dict(event=event, device=key[:12], **values)),
        file=sys.stderr,
        flush=True,
    )


def parse(raw, admin, devices):
    if len(raw) > 1024:
        return None
    try:
        msg = json.loads(raw)
        if (
            not isinstance(msg, dict)
            or msg.get("v") != 1
            or msg.get("device") not in devices
        ):
            return None
        if msg.get("op") not in (
            ("sleep", "restart") if admin else ("wake", "touch", "metric")
        ):
            return None
        if msg["op"] == "metric":
            n = msg.get("elapsed_ms")
            if (
                msg.get("reason")
                not in ("hit", "cold_timeout", "native_policy", "invalid_frame")
                or type(n) not in (int, float)
                or not 0 <= n <= 600000
            ):
                return None
        return msg
    except (ValueError, TypeError, RecursionError):
        return None


class Session:
    def __init__(self, cfg, key, device):
        self.cfg, self.key, self.d = cfg, key, device
        self.folder = Path(cfg["runtime"]["cache_root"]) / key
        self.state = "sleeping"
        self.process = self.pipe = None
        self.expiry = self.retry = self.begin = self.last = self.kill_at = 0
        self.failures = self.reconnects = 0
        self.total = self.current = self.frame_id = self.hits = self.fallbacks = 0
        self.session_id = ""
        self.hit_ms = 0.0
        self.reasons = {}
        self.restart = False
        self.last_summary = 0

    def metrics(self):
        return {
            "hits": self.hits,
            "fallbacks": self.fallbacks,
            "fallback_reasons": self.reasons,
            "avg_hit_ms": round(self.hit_ms / max(1, self.hits), 3),
            "reconnects": self.reconnects,
            "stream_bytes_total": self.total + self.current,
        }

    def status(self):
        return dict(
            state=self.state,
            worker_pid=self.process.pid if self.process else None,
            session_id=self.session_id,
            frame_id=self.frame_id,
            **self.metrics(),
        )

    def command(self, msg, now):
        op = msg["op"]
        if op == "metric":
            reason = msg["reason"]
            if reason == "hit":
                self.hits += 1
                self.hit_ms += msg["elapsed_ms"]
            else:
                self.fallbacks += 1
                self.reasons[reason] = self.reasons.get(reason, 0) + 1
                if self.reasons[reason] == 1:
                    log("fallback", self.key, reason=reason)
            if now - self.last_summary >= 60:
                self.last_summary = now
                log("metrics", self.key, **self.metrics())
            return
        if op == "sleep":
            self.expiry = 0
            self.restart = False
            self.stop(now, "explicit")
            return
        if op == "touch" and not self.expiry:
            return
        self.expiry = now + self.d["idle_timeout_sec"]
        if self.state == "sleeping":
            log("wake", self.key)
            self.retry = now
            self.state = "pending"
        elif op == "restart" or self.state == "stopping":
            self.restart = True
            if self.process:
                self.stop(now, "restart")
            else:
                self.retry = now

    def start(self, now):
        self.begin = self.last = now
        self.restart = False
        self.state = "starting"
        ctx = mp.get_context("spawn")
        self.pipe, tx = ctx.Pipe(duplex=False)
        device = self.d
        if self.failures and self.d["video_encoder"]:
            # Retry a failed explicit MediaCodec with the platform default.
            device = self.d | {"video_encoder": None}
            log("encoder_auto", self.key)
        proc = ctx.Process(target=worker.run, args=(self.cfg, device, self.key, tx))
        try:
            proc.start()
            self.process = proc
        except (OSError, RuntimeError):
            self.pipe.close()
            self.pipe = None
            self.backoff(now)
        finally:
            tx.close()

    def receive(self, now):
        try:
            msg = self.pipe.recv()
        except (EOFError, OSError):
            self.pipe.close()
            self.pipe = None
            (self.folder / "alive").unlink(missing_ok=True)
            return
        if msg[0] == "error":
            log("stream_error", self.key, error=msg[1])
            (self.folder / "alive").unlink(missing_ok=True)
            return
        if self.state not in ("starting", "streaming") or now >= self.expiry:
            return
        _, self.session_id, self.frame_id, self.current, stamp = msg
        self.last = stamp / 1e9
        try:
            cache.write_json(
                self.folder / "alive",
                {"session_id": self.session_id, "monotonic_ns": stamp},
            )
        except OSError:
            self.stop(now, "cache_io")
            return
        if self.state == "starting":
            self.state = "streaming"
            log("first_frame", self.key, elapsed_ms=round((now - self.begin) * 1000))
        if now - self.begin > 10:
            self.failures = 0

    def stop(self, now, reason):
        if self.state == "stopping":
            return
        (self.folder / "alive").unlink(missing_ok=True)
        if self.process:
            self.state = "stopping"
            self.kill_at = now + 26
            self.process.terminate()  # worker converts TERM into a cooperative stop
        else:
            self.state = "sleeping"
            self.failures = 0
        log("stop", self.key, reason=reason)

    def backoff(self, now):
        self.failures += 1
        self.reconnects += 1
        wait = self.d["reconnect_initial_ms"] * 2 ** min(16, self.failures - 1)
        self.retry = (
            now
            + min(self.d["reconnect_max_ms"], wait * random.uniform(0.9, 1.1)) / 1000
        )
        self.state = "backoff"
        log("reconnect", self.key, delay_ms=round((self.retry - now) * 1000))

    def reap(self, now):
        self.process.join()
        self.process.close()
        self.process = None
        if self.pipe:
            self.pipe.close()
            self.pipe = None
        cache.clear(self.folder)
        self.total += self.current
        self.frame_id = self.current = 0
        self.session_id = ""
        if self.expiry <= now:
            self.state = "sleeping"
            self.failures = self.expiry = 0
            log("sleep", self.key, **self.metrics())
        elif self.restart:
            self.retry, self.state = now, "pending"
        else:
            self.backoff(now)

    def tick(self, now, available):
        if self.state == "sleeping":
            return
        if self.state == "stopping":
            if now >= self.kill_at:
                self.process.kill()
                self.kill_at = now + 5
            return
        if now >= self.expiry:
            self.expiry = 0
            self.stop(now, "idle_timeout")
        elif self.process is None:
            if available and now >= self.retry:
                self.start(now)
        elif (
            self.state == "starting"
            and now - self.begin
            > self.d["startup_timeout_sec"] + 8 * self.cfg["adb"]["command_timeout_sec"]
        ):
            self.stop(now, "startup_timeout")
        elif self.state == "streaming" and now - self.last > max(
            5, self.cfg["client"]["heartbeat_timeout_ms"] / 500
        ):
            self.stop(now, "heartbeat_timeout")


def snapshot(root, sessions):
    cache.write_json(
        root / "status.json",
        {
            "pid": os.getpid(),
            "devices": {k: s.status() for k, s in sessions.items()},
            "metrics": {k: s.metrics() for k, s in sessions.items()},
        },
    )
