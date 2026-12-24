import signal
import threading
import time
from pathlib import Path

from . import cache, policy


def run(cfg, device, key, pipe, transport=None):
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    sent = 0
    folder = Path(cfg["runtime"]["cache_root"]) / key
    try:
        if transport is None:
            from . import video as transport
        import cv2

        cv2.setNumThreads(1)
        rt = cfg["runtime"]
        limit = rt["max_cache_bytes"] // rt["max_active_devices"]
        store = cache.Publisher(folder, limit, policy.build(device))

        def frame(image, total):
            nonlocal sent
            if total < 0:
                (folder / "alive").unlink(missing_ok=True)
                if not stop.is_set():
                    pipe.send(("error", "Disconnected"))
                return
            if stop.is_set():
                return
            if image is not None:
                store.publish(image)
            now = time.monotonic_ns()
            if store.seq and (not sent or now - sent >= 500_000_000):
                pipe.send(("frame", store.session, store.seq, total, now))
                sent = now

        if not stop.is_set():
            transport.stream(cfg, device, key, stop, frame)
    except Exception as exc:  # noqa: BLE001 - sanitize all codec/ADB failures at process boundary
        # Do not leak subprocess args, serials, credentials, or raw codec messages.
        pipe.send(("error", type(exc).__name__))
    finally:
        (folder / "alive").unlink(missing_ok=True)
        pipe.close()
