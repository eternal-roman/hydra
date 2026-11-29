#!/usr/bin/env bash
# Research P(up) confirmer. No order path. Idempotent.
# ZEC is flow-FAIL and is not started.
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

echo "========================================"
echo " HYDRA - Heartbeat P(up) confirmer"
echo "========================================"
echo
echo " Research / dashboard only. No order path."
echo " Writes heartbeat/data/heartbeat_status_BTC_USD.json"
echo " and heartbeat_status_ETH_USD.json"
echo

# [h] so this pgrep's own argv does not count as a running confirmer.
if pgrep -f "[h]eartbeat.*run --pair" >/dev/null 2>&1; then
  echo "Heartbeat already running -- skip launch."
  exit 0
fi

if [ -x "$ROOT/.venv/bin/heartbeat" ]; then
  HB=("$ROOT/.venv/bin/heartbeat")
elif command -v heartbeat >/dev/null 2>&1; then
  HB=(heartbeat)
else
  if [ -x "$ROOT/.venv/bin/python" ]; then
    PY="$ROOT/.venv/bin/python"
  elif command -v python >/dev/null 2>&1; then
    PY=python
  elif command -v python3 >/dev/null 2>&1; then
    PY=python3
  else
    echo "ERROR: heartbeat CLI not on PATH and python not found."
    echo "Install with:  pip install -e heartbeat"
    exit 0
  fi
  export PYTHONPATH="$ROOT/heartbeat/src${PYTHONPATH:+:$PYTHONPATH}"
  HB=("$PY" -m heartbeat.cli)
  echo "heartbeat not on PATH -- using $PY -m heartbeat.cli"
fi

mkdir -p "$ROOT/heartbeat/data"
(
  cd "$ROOT/heartbeat" || exit 1
  "${HB[@]}" run --pair BTC/USD --tf 1h
) &
sleep 2
(
  cd "$ROOT/heartbeat" || exit 1
  "${HB[@]}" run --pair ETH/USD --tf 1h
) &
echo "Heartbeat processes launched. Stop them to end the confirmer."
