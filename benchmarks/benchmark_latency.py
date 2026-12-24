"""Measure tap dispatch to first cached PNG containing a new, stable template."""

import time
from pathlib import Path

from benchmark_quality import match
from gateway import Gateway, cli, decode, emit, parser, positive, wait_for


def main():
    p = parser(__doc__)
    p.add_argument(
        "--tap",
        type=int,
        nargs=2,
        required=True,
        metavar=("X", "Y"),
        help="send exactly one tap on a disposable test screen",
    )
    p.add_argument("--template", type=Path, required=True)
    p.add_argument("--threshold", type=float, required=True)
    p.add_argument("--timeout", type=positive, default=10)
    args = p.parse_args()
    if min(args.tap) < 0 or not -1 < args.threshold <= 1:
        p.error("expected nonnegative coordinates and a threshold in (-1, 1]")
    template = decode(args.template.read_bytes())
    if not template.std(axis=(0, 1)).any():
        p.error("constant template")
    g = Gateway(args)
    with g.session():
        before = wait_for(g.streaming)
        _, frame = g.capture()
        if g.counters(before, 1)["hits"] != 1:
            raise RuntimeError("initial screenshot was not a cache hit")
        x, y = args.tap
        if x >= frame.shape[1] or y >= frame.shape[0]:
            p.error("tap outside screenshot")
        if match(frame, template)[0] >= args.threshold:
            raise RuntimeError("template already visible; no tap sent")
        before = g.status()
        start = time.monotonic()
        g.adb("shell", "input", "tap", str(x), str(y))
        requests = 0
        while time.monotonic() - start < args.timeout:
            ms, frame = g.capture()
            elapsed = time.monotonic() - start
            requests += 1
            score, _ = match(frame, template)
            if score >= args.threshold and elapsed <= args.timeout:
                if g.counters(before, requests)["hits"] != requests:
                    raise RuntimeError("a fallback contaminated the latency test")
                emit(
                    tap_to_decoded_png_ms=elapsed * 1000,
                    last_request_ms=ms,
                    samples=requests,
                    score=score,
                )
                return
        raise RuntimeError("no matching stable screen within timeout")


if __name__ == "__main__":
    cli(main)
