#!/usr/bin/env bash
# Read-only checks for a running installation. Never run adb or print device IDs.
set -uo pipefail
if (( $# )); then
    echo 'Usage: bash scripts/doctor.sh (run as the intended client user)'
    case $1 in -h|--help) exit 0 ;; *) exit 2 ;; esac
fi
base=/opt/adb-stream-gateway
runtime=/run/adb-stream-gateway
shm=/dev/shm/adb-stream-gateway
config=/etc/adb-stream-gateway/config.json
rc=0
fail() { echo "FAIL: $*" >&2; rc=1; }
check_mode() {
    [[ ! -L $1 && $(stat -c '%U:%G:%a' "$1" 2>/dev/null) == "$2" ]] || fail "$1 expected $2"
}
for path in /usr/bin/adb /usr/local/bin/adb-stream /usr/local/bin/asgctl "$base/venv/bin/python"; do
    [[ -x $path ]] || fail "$path missing or not executable"
done
systemctl is-active --quiet adb-stream-gateway.service || fail 'service inactive; inspect journalctl -u adb-stream-gateway'
check_mode "$config" root:adb-stream-read:640
check_mode "$runtime" adb-stream:adb-stream-read:750
check_mode "$shm" adb-stream:adb-stream-read:750
check_mode "$runtime/control.sock" adb-stream:adb-stream-read:660
check_mode "$runtime/admin.sock" adb-stream:adb-stream-admin:660
[[ -S $runtime/control.sock && -w $runtime/control.sock && -r $config && -x $shm ]] || fail 'client access; check adb-stream-read and log in again'
[[ -S $runtime/admin.sock ]] || fail 'admin socket missing'
if [[ -w $runtime/admin.sock ]]; then echo 'Admin socket: accessible'; else echo 'Admin socket: restricted (normal for readers)'; fi
df -h /dev/shm || fail 'shared memory unavailable'
if [[ -x $base/venv/bin/python && -r $config ]]; then
    "$base/venv/bin/python" -IB - "$base" "$config" <<'PY' || fail 'configuration, dependencies, server checksum or ADB endpoint'
import hashlib, os, pathlib, re, socket, sys
import av, cv2, numpy
sys.path.insert(0, sys.argv[1])
from asg.config import load
cfg, devices = load(sys.argv[2])
if not devices or any(d['serial'].startswith('<') for d in devices.values()):
    sys.exit('No concrete enabled device list; edit config.json')
server = pathlib.Path(cfg['scrcpy']['server_path'])
if server.is_symlink() or not server.is_file() or server.stat().st_mode & 0o022:
    sys.exit('Unsafe scrcpy-server')
if hashlib.sha256(server.read_bytes()).hexdigest() != '7e70323ba7f259649dd4acce97ac4fefbae8102b2c6d91e2e7be613fd5354be0':
    sys.exit('Unexpected scrcpy-server digest')
endpoint = os.environ.get('ADB_SERVER_SOCKET', '')
if cfg['adb']['server_socket'] not in ('inherit', endpoint):
    sys.exit('Client ADB_SERVER_SOCKET differs from configuration')
match = re.fullmatch(r'tcp:(?:(?:localhost|127\.0\.0\.1):)?([0-9]{1,5})', endpoint or 'tcp:5037')
if match:
    with socket.create_connection(('127.0.0.1', int(match[1])), timeout=2) as conn:
        conn.sendall(b'000chost:version')
        if conn.makefile('rb').read(4) != b'OKAY':
            sys.exit('No ADB host:version response')
    print('Local ADB Server: OK (client environment)')
else:
    print('Nonstandard endpoint: ADB probe skipped; verify manually')
PY
fi
if (( ! rc )); then echo 'Installation checks passed; device and video not tested.'; fi
exit "$rc"
