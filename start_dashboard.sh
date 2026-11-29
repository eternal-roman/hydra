#!/usr/bin/env bash
# Dashboard dev server. Restarts like start_dashboard.bat. No orders.
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT/dashboard"

echo "========================================"
echo " HYDRA Dashboard Server"
echo "========================================"
echo

while true; do
  echo "[$(date)] Starting dashboard..."
  npm run dev
  code=$?
  echo
  echo "[$(date)] Dashboard exited (code ${code}). Restarting in 5 seconds..."
  sleep 5
done
