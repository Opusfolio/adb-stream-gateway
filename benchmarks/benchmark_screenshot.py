"""Measure native, first request from sleep and sustained hot requests separately."""

import numpy as np
from gateway import Gateway, cli, emit, parser, positive, wait_for


def summary(times, total, commands_ok):
    result = {
        "requests": total,
        "command_success_rate": commands_ok / total,
        "valid_png_rate": len(times) / total,
        "valid_png": len(times),
    }
    if times:
        result.update(
            mean_ms=float(np.mean(times)),
            min_ms=min(times),
            p50_ms=float(np.percentile(times, 50)),
            p95_ms=float(np.percentile(times, 95)),
            p99_ms=float(np.percentile(times, 99)),
        )
    return result


def measure(g, phase, count, shape=None):
    times = []
    commands_ok = 0
    counters = {"hits": 0, "fallbacks": 0}
    tracked = phase in ("cold", "hot")
    if phase == "hot":
        before = g.status()
    for i in range(count):
        if phase == "cold":
            before = g.stop() if i else g.status()
        try:
            elapsed, image = g.capture(phase != "native")
        except RuntimeError:
            continue
        except ValueError:
            commands_ok += 1
            continue
        commands_ok += 1
        if shape is None:
            shape = image.shape
        if shape != image.shape:
            raise RuntimeError("resolution changed or scaling enabled")
        times.append(elapsed)
        if phase == "cold":
            wait_for(g.streaming)
            for key, value in g.counters(before, 1).items():
                counters[key] += value
    stats = summary(times, count, commands_ok)
    if phase == "hot" and len(times) == count:
        counters = g.counters(before, count)
    if tracked and len(times) == count:
        stats.update(counters)
    emit(phase=phase, **stats)
    if len(times) != count:
        raise RuntimeError(f"{phase}: incomplete or invalid PNG samples")
    return stats, shape


def main():
    p = parser(__doc__)
    p.add_argument("--count", type=positive, default=100)
    p.add_argument("--cold-count", type=positive, default=3)
    p.add_argument("--warmup", type=positive, default=5)
    p.add_argument(
        "--offline-wrapper",
        action="store_true",
        help="only compare native and wrapper while daemon is manually offline",
    )
    args = p.parse_args()
    g = Gateway(args)
    native, shape = measure(g, "native", args.count)
    if args.offline_wrapper:
        measure(g, "offline-wrapper", args.count, shape)
        return
    with g.session(wake=False):
        measure(g, "cold", args.cold_count, shape)
        before = g.status()
        for _ in range(args.warmup):
            g.capture()
        g.counters(before, args.warmup)
        wait_for(g.streaming)
        hot, _ = measure(g, "hot", args.count, shape)
        ok = hot["hits"] == args.count and hot["mean_ms"] <= 100
        emit(speedup=native["mean_ms"] / hot["mean_ms"], hot_target_met=ok)
        if not ok:
            raise RuntimeError("expected all cache hits and mean <= 100 ms")


if __name__ == "__main__":
    cli(main)
