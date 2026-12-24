import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath


def device_key(server, serial):
    return hashlib.sha256((server + "\0" + serial).encode()).hexdigest()


def check(condition, field):
    if not condition:
        raise ValueError("invalid " + field)


def integer(section, name, low, high):
    value = section[name]
    check(type(value) is int and low <= value <= high, name)


def load(path):
    path = Path(path).resolve()
    check(path.stat().st_size <= 1048576, "config size")
    cfg = json.loads(path.read_bytes())
    check(
        cfg["schema_version"] == 1
        and cfg["routing"]["mode"] == "allowlist"
        and not cfg["routing"].get("allow_unlisted_devices", False),
        "schema",
    )
    adb, sc, rt = (cfg[k] for k in ("adb", "scrcpy", "runtime"))
    check(adb["binary"] == "/usr/bin/adb" and adb["server_socket"], "adb")
    check(
        not any(
            os.getenv(k)
            for k in ("ANDROID_ADB_SERVER_PORT", "ANDROID_ADB_SERVER_ADDRESS")
        ),
        "legacy adb endpoint",
    )
    server = adb["server_socket"]
    if server == "inherit":
        server = os.getenv("ADB_SERVER_SOCKET", "")
    integer(adb, "command_timeout_sec", 1, 60)
    check(
        sc["version"] == "3.3.3"
        and sc["video_codec"] == "h264"
        and sc["control"] is False
        and sc["audio"] is False
        and sc["remote_directory"] == "/data/local/tmp"
        and PurePosixPath(sc["server_path"]).is_absolute(),
        "scrcpy",
    )
    for key in ("cache_root", "runtime_root"):
        root = PurePosixPath(rt[key])
        check(
            root.is_absolute() and len(root.parts) >= 3 and ".." not in root.parts, key
        )
    integer(rt, "max_active_devices", 1, 256)
    integer(rt, "max_cache_bytes", 1048576, 1 << 40)
    integer(cfg["client"], "heartbeat_timeout_ms", 1, 60000)
    integer(cfg["client"], "cold_wait_ms", 0, 10000)
    integer(cfg["client"], "poll_interval_ms", 1, 10000)
    devices, seen = {}, set()
    for item in cfg["devices"]:
        d = cfg["defaults"] | item
        serial = item["serial"]
        check(
            isinstance(serial, str)
            and re.fullmatch(r"[^\s\x00-\x1f-][^\s\x00-\x1f]{0,511}", serial)
            and serial not in seen,
            "serial",
        )
        seen.add(serial)
        check(type(item["enabled"]) is bool, "enabled")
        if not item["enabled"]:
            continue
        for name, lo, hi in [
            ("max_fps", 1, 240),
            ("video_bit_rate", 10000, 1000000000),
            ("max_size", 0, 16384),
            ("keyframe_interval_sec", 1, 600),
            ("idle_timeout_sec", 1, 86400),
            ("startup_timeout_sec", 1, 180),
            ("reconnect_initial_ms", 50, 60000),
            ("reconnect_max_ms", 50, 600000),
        ]:
            integer(d, name, lo, hi)
        check(d["reconnect_initial_ms"] <= d["reconnect_max_ms"], "backoff")
        check(
            d["video_encoder"] is None
            or re.fullmatch(r"[\w.-]+", d["video_encoder"], re.ASCII),
            "encoder",
        )
        d["policy_root"] = str(path.parent / "templates")
        devices[device_key(server, serial)] = d
    return cfg, devices
