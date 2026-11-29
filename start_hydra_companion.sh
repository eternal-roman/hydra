#!/usr/bin/env bash
# Paper companion watchdog. Same flags as start_hydra_companion.bat:
#   --pairs auto --mode competition --paper
# No real orders. Live execution stays off.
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
  eval "$(py -m hydra_platform --export-sh)"
fi

if [ -z "${HYDRA_COMPANION_NUDGES:-}" ]; then
  export HYDRA_COMPANION_NUDGES=1
fi

echo "========================================"
echo " HYDRA - Companion Mode (Paper)"
echo "========================================"
echo "  Chat + proposals:          ON"
echo "  Nudges:                    HYDRA_COMPANION_NUDGES=${HYDRA_COMPANION_NUDGES}"
echo "  Live execution:            OFF"
echo "  Trade mode:                --paper"
echo "========================================"
echo

port_busy() {
  py -c "import socket,sys; s=socket.socket(); s.settimeout(0.5); r=s.connect_ex(('127.0.0.1',8765)); s.close(); sys.exit(0 if r==0 else 1)"
}

STOP=0
trap 'STOP=1' INT TERM

while true; do
  if port_busy; then
    echo "ERROR: port 8765 is already in use."
    echo "A leftover process is answering dashboard login on that port."
    echo "Stop it, then rerun this launcher. The dashboard at :3000 talks to :8765."
    exit 1
  fi
  echo "[$(date)] Starting HYDRA agent..."
  py -u hydra_agent.py --pairs auto --mode competition --paper
  code=$?
  if [ "$STOP" = "1" ]; then
    echo "Stopped."
    exit 130
  fi
  echo
  echo "[$(date)] HYDRA exited (code ${code}). Restarting in 10 seconds..."
  echo "Press Ctrl+C to stop."
  sleep 10
  if [ "$STOP" = "1" ]; then
    echo "Stopped."
    exit 130
  fi
done
