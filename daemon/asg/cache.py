import json
import os
import secrets
import time
from pathlib import Path


def atomic(path, data):
    tmp = path.with_name("." + path.name + ".tmp")
    try:
        with tmp.open("wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(path, obj):
    atomic(path, json.dumps(obj, separators=(",", ":")).encode())


def clear(folder):
    folder = Path(folder)
    (folder / "alive").unlink(missing_ok=True)
    (folder / "meta.json").unlink(missing_ok=True)
    for glob in ("frame-*.png", ".frame-*.png.tmp", ".meta.json.tmp", ".alive.tmp"):
        for f in folder.glob(glob):
            f.unlink(missing_ok=True)


class Publisher:
    def __init__(self, folder, limit, policy):
        self.folder, self.limit, self.policy = Path(folder), limit, policy
        self.folder.mkdir(mode=0o750, exist_ok=True, parents=True)
        self.session = secrets.token_hex(16)
        self.seq = self.size = 0
        self.previous = None

    def publish(self, bgr):
        import cv2

        h, w = bgr.shape[:2]
        if max(w, h) > 16384 or w * h > 16777216:
            raise ValueError("frame dimensions")
        native = self.policy.native(bgr)
        ok, png = cv2.imencode(".png", bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
        if not ok or png.size > 64 * 1024**2 or png.size + self.size > self.limit:
            raise ValueError("cache limit")
        self.seq += 1
        dest = self.folder / f"frame-{self.session}-{self.seq}.png"
        atomic(dest, memoryview(png))
        write_json(
            self.folder / "meta.json",
            {
                "session_id": self.session,
                "frame_id": self.seq,
                "width": w,
                "height": h,
                "published_monotonic_ns": time.monotonic_ns(),
                "lossless_required": bool(native),
            },
        )
        if self.previous:
            self.previous.unlink(missing_ok=True)
        self.previous, self.size = dest, png.size


def preview(folder, timeout_ms=3000):
    """Passive read only; caller must supply a trusted per-device directory."""
    import re

    folder = Path(folder)
    for _ in range(2):
        try:
            meta = json.loads((folder / "meta.json").read_bytes())
            sid, seq = meta["session_id"], meta["frame_id"]
            if not re.fullmatch("[0-9a-f]{32}", sid) or type(seq) is not int:
                return None
            data = (folder / f"frame-{sid}-{seq}.png").read_bytes()
            alive = json.loads((folder / "alive").read_bytes())
            age = time.monotonic_ns() - alive["monotonic_ns"]
            if alive["session_id"] == sid and 0 <= age <= timeout_ms * 1000000:
                return data
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return None
