#!/usr/bin/env bash
# Dashboard plus the production agent watchdog.
# Heartbeat starts only inside start_hydra.sh when HYDRA_START_HEARTBEAT=1.
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

echo "========================================"
echo " HYDRA - Starting All Services"
echo "========================================"
echo
echo " Agent path = capital-preservation rails (not growth-alpha claim)."
echo " Heartbeat P(up) research: set HYDRA_START_HEARTBEAT=1 to start it."
echo " S3 shadow: set HYDRA_S3_STRATEGY=1 (still no orders)."
echo

bash "$ROOT/start_dashboard.sh" &
dash_pid=$!
cleanup() {
  if [ -n "${dash_pid:-}" ]; then
    kill "$dash_pid" >/dev/null 2>&1 || true
    if command -v pkill >/dev/null 2>&1; then
      pkill -P "$dash_pid" >/dev/null 2>&1 || true
    fi
  fi
}
trap cleanup EXIT

sleep 3
bash "$ROOT/start_hydra.sh"
