#!/usr/bin/env bash
# Dashboard plus an offline demo agent: synthetic prices, simulated fills,
# no exchange keys, no kraken-cli, nothing saved. The safe first run (M10,
# v2.36.0). Sign in with the local account; the dashboard opens on LIVE.
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

py() {
  if [ -x "$ROOT/.venv/bin/python" ]; then
    "$ROOT/.venv/bin/python" "$@"
  elif command -v python >/dev/null 2>&1; then
    python "$@"
  elif command -v python3 >/dev/null 2>&1; then
    python3 "$@"
  else
    echo "ERROR: python not found." >&2
    return 127
  fi
}

if py -c "import hydra_platform" >/dev/null 2>&1; then
  # Paths only, so the demo signs in with the same local account.
  eval "$(py -m hydra_platform --export-sh)"
fi

echo "========================================"
echo " HYDRA - Offline Demo"
echo "========================================"
echo
echo " Synthetic market data and simulated fills. No orders reach Kraken."
echo " Dashboard: http://localhost:3000"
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
py -u hydra_agent.py --demo
