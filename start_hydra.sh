#!/usr/bin/env bash
# Production watchdog. Same flags as start_hydra.bat:
#   --pairs auto --mode competition --resume
# Do not drop those flags. Heartbeat starts only when HYDRA_START_HEARTBEAT=1.
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

py() {
  if command -v python >/dev/null 2>&1; then
    python "$@"
  elif command -v python3 >/dev/null 2>&1; then
    python3 "$@"
  else
    echo "ERROR: python not found." >&2
    return 127
  fi
}

if py -c "import hydra_platform" >/dev/null 2>&1; then
  # Paths only. Existing repo .env / auth files stay put.
  eval "$(py -m hydra_platform --export-sh)"
fi

echo "========================================"
echo " HYDRA - Auto-Restart Launcher"
echo "========================================"
echo
echo " Pairs: auto. Mode: competition. Resume: on."
echo " Heartbeat P(up) research: set HYDRA_START_HEARTBEAT=1 to start it."
echo

if [ "${HYDRA_START_HEARTBEAT:-}" = "1" ]; then
  bash "$ROOT/start_heartbeat.sh"
fi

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
  py -u hydra_agent.py --pairs auto --mode competition --resume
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
