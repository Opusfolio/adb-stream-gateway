#!/usr/bin/env bash
set -euo pipefail
if (( $# )); then
    echo 'Usage: sudo bash scripts/uninstall.sh (keeps configuration, state and accounts)'
    case $1 in -h|--help) exit 0 ;; *) exit 2 ;; esac
fi
die() { echo "uninstall: $*" >&2; exit 1; }
[[ $EUID == 0 && -d /run/systemd/system ]] || die 'requires root on a Linux systemd host'
exec 9>/run/adb-stream-gateway.install.lock
flock -n 9 || die 'another installation or removal in progress'
base=/opt/adb-stream-gateway
unit=/etc/systemd/system/adb-stream-gateway.service
tmpfiles=/etc/tmpfiles.d/adb-stream-gateway.conf
shm=/dev/shm/adb-stream-gateway
[[ ! -L $base ]] || die "unexpected symlink: $base"
if [[ ! -e $base ]]; then echo 'Not installed'; exit 0; fi
[[ -f $base/.managed && $(stat -c '%u:%a' "$base") == 0:755 ]] || die "unmanaged directory: $base"
for path in "$unit" "$tmpfiles"; do
    [[ ! -L $path && ( ! -e $path || ( -f $path && $(head -n 1 "$path") == '# Managed by adb-stream-gateway installer' ) ) ]] || die "refusing to remove $path"
done
if [[ -f $unit ]]; then
    systemctl stop adb-stream-gateway.service
    systemctl disable adb-stream-gateway.service
fi
rm -f -- "$unit" "$tmpfiles"
systemctl daemon-reload
for tool in adb-stream asgctl; do
    path=/usr/local/bin/$tool
    if [[ $(readlink "$path" || :) == "$base/current/bin/$tool" ]]; then rm -- "$path"; fi
done
if [[ -d $shm && ! -L $shm && $(stat -c %u "$shm") == "$(id -u adb-stream)" ]]; then
    rm -rf --one-file-system -- "$shm"
fi
rm -rf --one-file-system -- "$base"
echo 'Removed. Kept /etc/adb-stream-gateway, systemd drop-ins, /var/lib/adb-stream-gateway, users and groups.'
