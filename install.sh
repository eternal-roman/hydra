#!/usr/bin/env bash
# One-command install for Linux and macOS (audit section 9).
#   bash install.sh
# Finds Python 3.11+ (or uses uv to fetch one), creates .venv, installs Hydra
# editable with its dev tools and the heartbeat package, writes the desktop
# program (a Freedesktop entry, or a macOS app) over any older Hydra shortcut,
# then runs `hydra setup` (dashboard packages, kraken-cli check, doctor). It
# never downloads kraken-cli itself. Safe to re-run.
set -eu
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

pick_python() {
  for cand in python3.12 python3.11 python3.13 python3 python; do
    if command -v "$cand" >/dev/null 2>&1 \
      && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      echo "$cand"
      return 0
    fi
  done
  return 1
}

if [ ! -x .venv/bin/python ]; then
  if PY="$(pick_python)"; then
    echo "install: creating .venv with $PY"
    "$PY" -m venv .venv
  elif command -v uv >/dev/null 2>&1; then
    echo "install: no Python 3.11+ on PATH; creating .venv with uv"
    uv venv --python 3.12 .venv
  else
    echo "install: needs Python 3.11 or newer (or uv: https://docs.astral.sh/uv/)." >&2
    exit 1
  fi
fi

VPY="$ROOT/.venv/bin/python"
"$VPY" -m pip install --upgrade pip >/dev/null
echo "install: installing Hydra (editable) and the heartbeat package"
"$VPY" -m pip install -e ".[dev]" -e heartbeat
echo "install: desktop program, replacing any that point at an older install"
"$VPY" -m hydra_cli shortcuts --apply
"$VPY" -m hydra_cli setup "$@"
echo
echo "install: done. Activate with: source .venv/bin/activate"
