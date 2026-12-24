#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
unset ADB_SERVER_SOCKET ANDROID_SERIAL ANDROID_ADB_SERVER_ADDRESS ANDROID_ADB_SERVER_PORT ASG_CONFIG
export PYTHONPATH="$PWD/daemon"
export PYTHONDONTWRITEBYTECODE=1
for f in scripts/*.sh; do bash -n "$f"; done
sh -n scripts/fetch-scrcpy.sh
(cd client && go vet ./... && go test -count=1 -cover ./...)
python -m asg --check --config config/gateway.example.json
python -m unittest discover -s tests -v
python -m unittest discover -s benchmarks -v
