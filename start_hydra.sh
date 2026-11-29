#!/usr/bin/env bash
# Production watchdog. Same flags as start_hydra.bat:
#   --pairs auto --mode competition --resume
# Do not drop those flags. Heartbeat starts only when HYDRA_START_HEARTBEAT=1.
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

# PID listening on :8765, or nothing when no tool can tell.
port_holder() {
  if command -v lsof >/dev/null 2>&1; then
    lsof -t -iTCP:8765 -sTCP:LISTEN 2>/dev/null | head -n 1
  elif command -v ss >/dev/null 2>&1; then
    ss -ltnpH 'sport = :8765' 2>/dev/null | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | head -n 1
  fi
}

STOP=0
trap 'STOP=1' INT TERM

while true; do
  # M13 (v2.36.0): a busy :8765 at restart (a lingering socket, or an agent
  # started from Settings) used to end this watchdog for good, leaving the
  # agent down. Wait with backoff instead, and name who holds the port.
  wait_s=10
  while port_busy; do
    holder="$(port_holder)"
    echo "[$(date)] Port 8765 is in use${holder:+ by PID $holder}. Checking again in ${wait_s}s."
    echo "  If that is a leftover agent, stop it${holder:+ (kill $holder)}. Ctrl+C quits this launcher."
    sleep "$wait_s"
    if [ "$STOP" = "1" ]; then
      echo "Stopped."
      exit 130
    fi
    if [ "$wait_s" -lt 60 ]; then wait_s=$((wait_s * 2)); fi
    if [ "$wait_s" -gt 60 ]; then wait_s=60; fi
  done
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
