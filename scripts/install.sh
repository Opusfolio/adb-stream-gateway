#!/usr/bin/env bash
set -euo pipefail
umask 022
usage() { echo 'Usage: sudo bash scripts/install.sh [--enable]'; }
die() { echo "install: $*" >&2; exit 1; }
case ${1:-} in
    -h|--help) usage; exit 0 ;;
    ''|--enable) ;;
    *) usage >&2; exit 2 ;;
esac
(( $# <= 1 )) || { usage >&2; exit 2; }
[[ $EUID == 0 && -d /run/systemd/system ]] || die 'requires root on a Linux systemd host'
src=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
base=/opt/adb-stream-gateway
etc=/etc/adb-stream-gateway
unit=/etc/systemd/system/adb-stream-gateway.service
tmpfiles=/etc/tmpfiles.d/adb-stream-gateway.conf
shm=/dev/shm/adb-stream-gateway
for tool in go python3 systemctl systemd-tmpfiles flock curl sha256sum getent groupadd useradd; do
    command -v "$tool" >/dev/null || die "missing $tool"
done
python3 -Ic 'import sys; sys.exit(sys.version_info < (3, 11))' || die 'Python 3.11+ required'
exec 9>/run/adb-stream-gateway.install.lock
flock -n 9 || die 'another installation or removal in progress'
for path in "$base" "$etc"; do
    [[ ! -L $path && ( ! -e $path || $(stat -c '%u:%a' "$path") =~ ^0:7[05][05]$ ) ]] || die "unsafe directory: $path"
done
[[ ! -e $base || -f $base/.managed ]] || die "unmanaged installation at $base"
[[ ! -L $etc/config.json && ( ! -e $etc/config.json || -f $etc/config.json ) ]] || die 'unsafe config path'
for path in "$unit" "$tmpfiles"; do
    [[ ! -L $path && ( ! -e $path || ( -f $path && $(head -n 1 "$path") == '# Managed by adb-stream-gateway installer' ) ) ]] || die "refusing to replace $path"
done
for tool in adb-stream asgctl; do
    path=/usr/local/bin/$tool
    [[ ( ! -e $path && ! -L $path ) || $(readlink "$path") == "$base/current/bin/$tool" ]] || die "refusing to replace $path"
done
for group in adb-stream-read adb-stream-admin; do
    getent group "$group" >/dev/null || groupadd --system "$group"
    [[ $(getent group "$group" | cut -d: -f3) != 0 ]] || die "invalid group: $group"
done
if ! getent passwd adb-stream >/dev/null; then
    useradd --system --no-create-home --home-dir /var/lib/adb-stream-gateway --shell /usr/sbin/nologin --gid adb-stream-read adb-stream
fi
[[ $(id -u adb-stream) != 0 && $(id -gn adb-stream) == adb-stream-read && $(getent passwd adb-stream | cut -d: -f7) == */nologin ]] || die 'incompatible adb-stream account'
[[ ! -L $shm && ( ! -e $shm || ( -d $shm && $(stat -c %u "$shm") == "$(id -u adb-stream)" ) ) ]] || die "unsafe $shm"
[[ -x /usr/bin/adb ]] || die 'install native /usr/bin/adb first'
mkdir -p /usr/local/bin /etc/tmpfiles.d
install -d -m 0755 "$base"
touch "$base/.managed"
# Build in its final location: venv entry points embed absolute paths.
release=$(mktemp -d "$base/release.XXXXXXXX")
cleanup() {
    if [[ $(readlink "$base/current" || :) != "${release##*/}" ]]; then
        rm -rf -- "$release"
    fi
}
trap cleanup EXIT
mkdir "$release/bin" "$release/lib"
for tool in adb-stream asgctl; do
    (cd "$src/client" && CGO_ENABLED=0 go build -trimpath -o "$release/bin/$tool" "./cmd/$tool")
done
python3 -Im venv "$release/venv"
"$release/venv/bin/python" -Im pip install -r "$src/daemon/requirements.txt"
cp -R "$src/daemon/asg" "$release/asg"
chmod -R a+rX,go-w "$release/asg"
sh "$src/scripts/fetch-scrcpy.sh" "$release/lib/scrcpy-server"
chmod 0644 "$release/lib/scrcpy-server"
chmod 0755 "$release"
install -d -o root -g adb-stream-read -m 0750 "$etc"
if [[ ! -e $etc/config.json ]]; then
    install -o root -g adb-stream-read -m 0640 "$src/config/gateway.example.json" "$etc/config.json"
else
    chown root:adb-stream-read "$etc/config.json"
    chmod 0640 "$etc/config.json"
fi
old=$(readlink "$base/current" || :)
active=no
if systemctl is-active --quiet adb-stream-gateway.service; then active=yes; fi
install -m 0644 "$src/deploy/adb-stream-gateway.conf" "$tmpfiles"
systemd-tmpfiles --create "$tmpfiles"
install -m 0644 "$src/deploy/adb-stream-gateway.service" "$unit"
for dir in asg venv lib; do ln -sfnT "current/$dir" "$base/$dir"; done
for tool in adb-stream asgctl; do ln -sfnT "$base/current/bin/$tool" "/usr/local/bin/$tool"; done
systemctl daemon-reload
ln -sfnT "${release##*/}" "$base/current"
if [[ ${1:-} == --enable ]]; then systemctl enable adb-stream-gateway.service; fi
if [[ $active == yes || ${1:-} == --enable ]]; then
    systemctl restart adb-stream-gateway.service
fi
if [[ $old =~ ^release\.[a-zA-Z0-9]{8}$ && $old != "${release##*/}" ]]; then rm -rf -- "$base/$old"; fi
echo "Installed. Review $etc/config.json; start with systemctl enable --now adb-stream-gateway.service"
