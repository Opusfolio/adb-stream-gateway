"""Verify natural idle shutdown without polling ADB during the idle window."""

import json
import re
import time
from pathlib import Path

from gateway import Gateway, cli, cpu_ticks, emit, parser, positive, usage, wait_for


def resources(g):
    forwards = set(g.adb("forward", "--list").splitlines())
    ps = g.adb("shell", "ps", "-A", "-o", "PID,ARGS").splitlines()
    servers = {
        row.split()[0]
        for row in ps
        if b"com.genymobile.scrcpy.Server" in row
        or re.search(rb"\basg-[0-9a-f]{24}\b", row)
    }
    return forwards, servers


def check_started(g, initial, active):
    added = active[0] - initial[0]
    if len(added) != 1 or len(active[1] - initial[1]) != 1:
        raise RuntimeError("cannot identify exactly one new forward and Android server")
    parts = next(iter(added)).split()
    if (
        len(parts) != 3
        or parts[0] != g.args.serial.encode()
        or not re.fullmatch(rb"localabstract:scrcpy_[0-9a-f]{8}", parts[2])
    ):
        raise RuntimeError("unexpected forward; isolate the ADB server")


def check_cleanup(g, initial, worker, folder):
    def resources_restored():
        return (
            not Path(f"/proc/{worker}").exists()
            and (not folder.exists() or not any(folder.iterdir()))
            and resources(g) == initial
        )

    wait_for(resources_restored, 10)


def main():
    p = parser(__doc__)
    p.add_argument(
        "--idle-timeout",
        type=positive,
        default=90,
        help="expected configured timeout; does not change it",
    )
    p.add_argument(
        "--observe-seconds",
        type=positive,
        default=150,
        help="target total seconds from final wake, including idle timeout",
    )
    args = p.parse_args()
    if args.observe_seconds <= args.idle_timeout + 10:
        p.error("allow more than 10 s beyond --idle-timeout")
    g = Gateway(args)
    baseline = g.status(exclusive=True)
    config = json.loads(Path("/etc/adb-stream-gateway/config.json").read_bytes())
    folder = Path(config["runtime"]["cache_root"]) / g.key
    initial = resources(g)
    with g.session():
        active = wait_for(g.streaming)
        worker = active["worker_pid"]
        cpu_ticks(worker)
        check_started(g, initial, resources(g))
        if not (folder / "meta.json").exists():
            raise RuntimeError("active cache not visible")
        t0 = time.monotonic()
        g.control("wake")
        asleep = wait_for(g.sleeping, args.idle_timeout + 15)
        delay = time.monotonic() - t0
        check_cleanup(g, initial, worker, folder)
        if asleep["stream_bytes_total"] <= baseline["stream_bytes_total"]:
            raise RuntimeError("stream byte counter did not advance while active")
        if (
            delay < args.idle_timeout - 1
            or asleep["daemon_pid"] != active["daemon_pid"]
        ):
            raise RuntimeError("premature shutdown or daemon restart")
        pid = asleep["daemon_pid"]
        start = cpu_ticks(pid)
        t = time.monotonic()
        time.sleep(max(5, args.observe_seconds - (t - t0)))
        seconds = time.monotonic() - t
        cpu = usage(pid, start, seconds)
        end = g.status(exclusive=True)
        delta = end["stream_bytes_total"] - asleep["stream_bytes_total"]
        emit(
            sleep_after_sec=delay,
            observed_sleep_sec=seconds,
            daemon_cpu_pct=cpu,
            video_bytes_delta=delta,
            video_Bps=delta / seconds,
            worker_exited=True,
            forwards_restored=True,
            android_servers_restored=True,
        )
        if delta or end["daemon_pid"] != pid or end["hits"] != asleep["hits"]:
            raise RuntimeError("unexpected activity while sleeping")
        elapsed, _ = g.capture()
        resumed = wait_for(g.streaming)
        cold = g.counters(end, 1)
        before = g.status()
        hot_ms, _ = g.capture()
        if g.counters(before, 1)["hits"] != 1:
            raise RuntimeError("no hot hit after automatic sleep")
        emit(rewake_ms=elapsed, first_request=cold, hot_ms=hot_ms)
    check_cleanup(g, initial, resumed["worker_pid"], folder)
    emit(explicit_sleep_cleanup=True)


if __name__ == "__main__":
    cli(main)
