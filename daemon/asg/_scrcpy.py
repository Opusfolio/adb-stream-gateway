"""One owned Android server + one adb forward. Caller serializes each device key."""

import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import tempfile
from pathlib import Path

VERSION = "3.3.3"
SHA256 = "7e70323ba7f259649dd4acce97ac4fefbae8102b2c6d91e2e7be613fd5354be0"


class Session:
    def __init__(self, cfg, device, key):
        if not re.fullmatch("[0-9a-f]{64}", key):
            raise ValueError("invalid video device key")
        self.journal = (
            Path(cfg["runtime"]["runtime_root"]) / "sessions" / (key + ".video.json")
        )
        self.device = device
        self.scrcpy = cfg["scrcpy"]
        self.adb = cfg["adb"]
        self.env = os.environ.copy()
        if self.adb["server_socket"] != "inherit":
            self.env["ADB_SERVER_SOCKET"] = self.adb["server_socket"]
        self.serial = device["serial"]
        scope = [
            self.serial,
            self.env.get("ADB_SERVER_SOCKET"),
            self.scrcpy["remote_directory"],
        ]
        self.scope = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
        self.prefix = [self.adb["binary"], "-s", self.serial]
        self.process = None

    def run(self, *args):
        try:
            result = subprocess.run(
                [*self.prefix, *args],
                check=False,
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=self.adb["command_timeout_sec"],
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError("adb " + args[0] + " timed out") from None
        if result.returncode:
            raise RuntimeError("adb " + args[0] + " failed")
        return result.stdout.decode("utf-8", "replace").strip()

    def save(self):
        with tempfile.NamedTemporaryFile(
            dir=self.journal.parent, mode="w", delete=False
        ) as f:
            json.dump(self.record, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, self.journal)

    def bind(self, record):
        if (
            record["scope"] != self.scope
            or not re.fullmatch("[0-7][0-9a-f]{7}", record["scid"])
            or not re.fullmatch("[0-9a-f]{24}", record["nonce"])
            or (record["port"] is not None and not 0 < record["port"] < 65536)
        ):
            raise ValueError("invalid video journal or changed adb scope")
        directory = self.scrcpy["remote_directory"].rstrip("/")
        if not re.fullmatch(
            r"(/[A-Za-z0-9_.-]+)+", directory
        ) or ".." in directory.split("/"):
            raise ValueError("invalid scrcpy directory")
        self.record = record
        self.remote = "localabstract:scrcpy_" + record["scid"]
        self.name = "asg-" + record["nonce"]
        self.jar = directory + "/" + self.name + ".jar"
        self.pid = directory + "/" + self.name + ".pid"

    def launch_command(self):
        d = self.device
        options = [
            "app_process",
            "/",
            "--nice-name=" + self.name,
            "com.genymobile.scrcpy.Server",
            VERSION,
            "scid=" + self.record["scid"],
            "tunnel_forward=true",
            "audio=false",
            "control=false",
            "cleanup=false",
            "video_codec=h264",
            "send_dummy_byte=true",
            "send_device_meta=false",
            "send_codec_meta=true",
            "send_frame_meta=true",
            "max_fps=" + str(d["max_fps"]),
            "max_size=" + str(d["max_size"]),
            "video_bit_rate=" + str(d["video_bit_rate"]),
            "video_codec_options=i-frame-interval:int="
            + str(d["keyframe_interval_sec"]),
        ]
        if d.get("video_encoder"):
            options.append("video_encoder=" + d["video_encoder"])
        # Use exec so $$ is also the Android VM pid. No arbitrary shell from IPC.
        return (
            f"umask 077 && chmod 444 {self.jar} && sum=$(sha256sum {self.jar}) && "
            f'[ "${{sum%% *}}" = {SHA256} ] && echo $$ > {self.pid} && '
            f"export CLASSPATH={self.jar} && exec " + shlex.join(options)
        )

    def start(self):
        server = Path(self.scrcpy["server_path"])
        if (
            self.scrcpy["version"] != VERSION
            or hashlib.sha256(server.read_bytes()).hexdigest() != SHA256
        ):
            raise ValueError("unverified scrcpy-server; expected v" + VERSION)
        self.bind(
            {
                "scope": self.scope,
                "nonce": secrets.token_hex(12),
                "scid": f"{secrets.randbits(31):08x}",
                "port": None,
            }
        )
        # Write intent first, including the target of tcp:0 before adb assigns a port.
        self.save()
        self.run("push", str(server), self.jar)
        value = self.run("forward", "tcp:0", self.remote)
        if not value.isdecimal() or not 0 < int(value) < 65536:
            raise RuntimeError("adb did not allocate a TCP port")
        self.record["port"] = int(value)
        self.save()
        self.process = subprocess.Popen(
            [*self.prefix, "shell", "-T", self.launch_command()],
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return self.adb["forward_host"], int(value)

    def check(self):
        if self.process.poll() is not None:
            raise ConnectionError("scrcpy shell exited")

    def remove_forward(self):
        port = self.record["port"]
        # Never remove a reused port, even if it now belongs to the same serial.
        targets = []
        for row in self.run("forward", "--list").splitlines():
            fields = row.split()
            if len(fields) != 3 or fields[0] != self.serial or fields[2] != self.remote:
                continue
            if re.fullmatch("tcp:[0-9]{1,5}", fields[1]) and (
                port is None or fields[1] == f"tcp:{port}"
            ):
                targets.append(fields[1])
        if len(targets) > 1:
            raise RuntimeError("ambiguous pending video forward")
        if targets:
            self.run("forward", "--remove", targets[0])

    def remove_remote(self):
        # A pid alone is never proof of ownership. Android app_process sets argv[0]
        # to --nice-name. Validate it again before escalating a delayed exit.
        command = f"""p=$(cat {self.pid} 2>/dev/null)
owned() {{ [ "$(tr '\\000' '\\n' < /proc/$p/cmdline 2>/dev/null | head -n 1)" = {self.name} ]; }}
case "$p" in
  ''|0*|1|*[!0-9]*) ;;
  *) if owned; then
       kill -TERM "$p" || exit 1
       sleep 0.2
       if owned; then kill -KILL "$p" || exit 1; fi
     fi ;;
esac
rm -f {self.pid} {self.jar}"""
        self.run("shell", "-T", command)

    def cleanup(self):
        try:
            self.bind(json.loads(self.journal.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return
        try:
            try:
                self.remove_forward()
            finally:
                self.remove_remote()
        finally:
            if self.process is not None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        # Offline or interrupted: keep the journal for next recovery, not a global purge.
        self.journal.unlink()
