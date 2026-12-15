#!/usr/bin/env bash
# Quick LAN probe — set INSTANTPOT_HOST (default 192.168.8.165) and INSTANTPOT_SSID for bootstrap auth.
set -euo pipefail
HOST="${INSTANTPOT_HOST:-192.168.8.165}"
SSID="${INSTANTPOT_SSID:-Unity}"
PY="${INSTANTPOT_PYTHON:-arch -arm64 /usr/bin/python3}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
$PY -m instantpot_local commands list
$PY -m instantpot_local commands test --live --host "$HOST" --ssid "$SSID"