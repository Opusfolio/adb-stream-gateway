"""Plan a quality matrix, or explicitly apply it on an isolated systemd test host."""

import itertools
import json
import math
import os
import signal
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import cv2
import numpy as np
from gateway import (
    Gateway,
    cli,
    cpu_ticks,
    decode,
    emit,
    parser,
    positive,
    run,
    usage,
    wait_for,
)

CONFIG = Path("/etc/adb-stream-gateway/config.json")
UNIT = "adb-stream-gateway.service"


def matrix(args):
    rates = [
        positive(s[:-1]) * 1_000_000 if s.upper().endswith("M") else positive(s)
        for s in args.bitrates.split(",")
    ]
    for b, f, k in itertools.product(
        rates,
        map(positive, args.fps.split(",")),
        map(positive, args.keyframe_intervals.split(",")),
    ):
        if not (10_000 <= b <= 1_000_000_000 and f <= 240 and k <= 600):
            raise ValueError("profile outside gateway configuration limits")
        yield {"video_bit_rate": b, "max_fps": f, "keyframe_interval_sec": k}


def ssim(a, b):
    def blur(x):
        return cv2.GaussianBlur(x, (11, 11), 1.5)

    x, y = [cv2.cvtColor(im, cv2.COLOR_BGR2GRAY).astype(np.float32) for im in (a, b)]
    u, v = blur(x), blur(y)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    lum = (2 * u * v + c1) / (u * u + v * v + c1)
    contrast = (2 * (blur(x * y) - u * v) + c2) / (
        blur(x * x) - u * u + blur(y * y) - v * v + c2
    )
    return float(np.mean(lum * contrast))


def match(image, template):
    if any(x > y for x, y in zip(template.shape, image.shape)):
        raise ValueError("template larger than screen")
    _, score, _, xy = cv2.minMaxLoc(
        cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED)
    )
    return score, xy


def compare(a, b, templates, threshold):
    if a.shape != b.shape:
        raise ValueError("native and stream dimensions differ")
    errors = cv2.absdiff(a, b)
    mse = float(np.mean(errors.astype(np.float32) ** 2))
    result = {
        "size_wh": list(a.shape[1::-1]),
        "identical": mse == 0,
        "ssim_gray": ssim(a, b),
        "psnr_db": 10 * math.log10(255**2 / mse) if mse else None,
        "templates": {},
    }
    for name, template in templates.items():
        native, (x, y) = match(a, template)
        stream, xy = match(b, template)
        h, w = template.shape[:2]
        roi = errors[y : y + h, x : x + w]
        fixed, _ = match(b[y : y + h, x : x + w], template)
        result["templates"][name] = {
            "native": native,
            "stream": stream,
            "drop": native - stream,
            "native_xy": [x, y],
            "stream_xy": xy,
            "fixed_roi_score": fixed,
            "roi_mae_rgb": roi.mean(axis=(0, 1))[::-1].tolist(),
        }
    if threshold is not None:
        result["threshold"] = threshold
        for kind in ("native", "stream", "fixed_roi_score"):
            result[kind + "_pass_rate"] = sum(
                t[kind] >= threshold for t in result["templates"].values()
            ) / len(templates)
    return result


def load_templates(directory):
    images = {}
    for path in sorted(directory.glob("*.png")):
        im = decode(path.read_bytes())
        if not im.std(axis=(0, 1)).any():
            raise ValueError("constant template: " + path.name)
        images[path.name] = im
    if not images:
        raise ValueError("expected non-constant *.png templates")
    return images


def restart(g):
    run("systemctl", "restart", UNIT)

    def daemon_ready():
        try:
            state = g.sleeping()
            return state and state["daemon_pid"] == int(
                run("systemctl", "show", UNIT, "-p", "MainPID", "--value")
            )
        except (OSError, RuntimeError, ValueError):
            return False

    wait_for(daemon_ready)


@contextmanager
def transaction(path, serial, reload_service):
    # Keep the original inode (including ACLs, ownership and formatting) for rollback.
    backup = path.with_name(path.name + ".before-benchmark")
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular configuration file")
    original = path.read_bytes()
    cfg = json.loads(original)
    targets = [d for d in cfg["devices"] if d["serial"] == serial and d.get("enabled")]
    if len(targets) != 1:
        raise ValueError("expected exactly one enabled device entry")
    device = targets[0]
    metadata = path.stat()
    os.link(path, backup)  # exclusive: never overwrite a recovery copy
    expected = pending = original

    def apply(profile):
        nonlocal expected, pending
        device.update(profile, max_size=0, policy={"enabled": False})
        data = json.dumps(cfg, ensure_ascii=False, indent=2).encode() + b"\n"
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
        try:
            temp.write_bytes(data)
            if hasattr(os, "chown"):
                os.chown(temp, metadata.st_uid, metadata.st_gid)
            temp.chmod(metadata.st_mode & 0o777)
            if path.read_bytes() != expected:
                raise RuntimeError("configuration changed concurrently")
            pending = data  # rollback also covers interruption immediately after rename
            os.replace(temp, path)
            expected = data
            reload_service()
        finally:
            temp.unlink(missing_ok=True)

    try:
        yield apply
    finally:
        if (
            path.read_bytes() not in (expected, pending)
            or backup.read_bytes() != original
        ):
            raise RuntimeError(
                f"concurrent edit; inspect {backup} before manual recovery"
            )
        if path.samefile(backup):
            backup.unlink()
        else:
            os.replace(backup, path)
            reload_service()


def sample(g, args, templates):
    with g.session():
        native_ms, native = g.capture(False)
        start = wait_for(g.streaming)
        worker = start["worker_pid"]
        ticks = cpu_ticks(worker)
        t = time.monotonic()
        time.sleep(args.sample_seconds)
        elapsed = time.monotonic() - t
        cpu = usage(worker, ticks, elapsed)
        gateway_ms, frame = g.capture()
        if g.counters(start, 1)["hits"] != 1:
            raise RuntimeError("fallback cannot serve as a stream sample")
        end = wait_for(g.streaming)
        video_seconds = time.monotonic() - t
        delta = end["stream_bytes_total"] - start["stream_bytes_total"]
        if (
            end["worker_pid"] != worker
            or start["session_id"] != end["session_id"]
            or delta < 0
        ):
            raise RuntimeError("worker/session changed during sampling")
    return dict(
        native_ms=native_ms,
        gateway_ms=gateway_ms,
        worker_cpu_pct=cpu,
        video_sample_sec=video_seconds,
        approx_video_Bps=delta / video_seconds,
        **compare(native, frame, templates, args.threshold),
    )


def interrupted(*_):
    raise KeyboardInterrupt


def main():
    p = parser(__doc__)
    p.add_argument("--bitrates", default="4M,8M,12M,16M,24M")
    p.add_argument("--fps", default="10,15,20")
    p.add_argument("--keyframe-intervals", default="1,2,3")
    p.add_argument("--templates", type=Path, required=True)
    p.add_argument("--threshold", type=float)
    p.add_argument("--sample-seconds", type=positive, default=10)
    p.add_argument(
        "--apply-and-restart",
        action="store_true",
        help="temporarily edit system configuration and restart the entire service",
    )
    args = p.parse_args()
    if args.threshold is not None and not -1 <= args.threshold <= 1:
        p.error("threshold must be in [-1,1]")
    profiles = list(matrix(args))
    templates = load_templates(args.templates)
    if not args.apply_and_restart:
        emit(plan_only=True, profiles=profiles, templates=list(templates))
        return
    g = Gateway(args)
    run("systemctl", "is-active", "--quiet", UNIT)
    g.status(exclusive=True)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    with transaction(CONFIG, args.serial, lambda: restart(g)) as apply:
        for profile in profiles:
            g.status(exclusive=True)
            apply(profile)
            emit(requested=profile, **sample(g, args, templates))
    emit(restored=True)


if __name__ == "__main__":
    cli(main)
