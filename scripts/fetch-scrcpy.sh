#!/bin/sh
# The release server is a DEX archive, not the desktop client.
set -eu
version=3.3.3
sha256=7e70323ba7f259649dd4acce97ac4fefbae8102b2c6d91e2e7be613fd5354be0
out=${1:-build/scrcpy-server}
mkdir -p -- "$(dirname -- "$out")"
tmp=$(mktemp -- "$out.XXXXXX")
trap 'rm -f -- "$tmp"' EXIT
trap 'exit 1' INT TERM HUP
curl -fsSL --proto '=https' --proto-redir '=https' --retry 2 --max-time 120 \
    -o "$tmp" "https://github.com/Genymobile/scrcpy/releases/download/v$version/scrcpy-server-v$version"
actual=$(sha256sum < "$tmp")
[ "${actual%% *}" = "$sha256" ] || { echo 'scrcpy-server checksum mismatch' >&2; exit 1; }
chmod 0644 "$tmp"
mv -fT -- "$tmp" "$out"
