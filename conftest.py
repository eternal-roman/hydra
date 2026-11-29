"""Repo-root pytest config.

Without this, a bare `pytest tests/` fails on every file with
`ModuleNotFoundError: No module named 'hydra_agent'` — only `python -m pytest`
worked, because that form injects CWD into sys.path. About half the test files
paper over it with their own `sys.path.insert` preamble and half do not, so the
failure depended on which file pytest happened to import first.

Runtime-file isolation (M1, v2.36.0): before any test module imports
`hydra_auth`, `hydra_ws_server` or `hydra_brain`, every per-machine file they
write is pointed at one throwaway directory. A bare `pytest` used to plant
`hydra_users.db` (0644), `hydra_auth_state.json` (JWT secret and Fernet key),
`hydra_ws_token.json` and `hydra_brain.jsonl` in the repo root, and the agent
then preferred those repo files over the per-user runtime directory. A test
that constructs a broadcaster also rewrote the live dashboard token, locking a
running dashboard out of its agent. Set unconditionally: an operator shell
that exported the launcher paths must not point the suite at real secrets.
"""

import atexit
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_RUNTIME = tempfile.mkdtemp(prefix="hydra_pytest_runtime_")
atexit.register(lambda: shutil.rmtree(_RUNTIME, ignore_errors=True))
os.environ["HYDRA_AUTH_DB_PATH"] = os.path.join(_RUNTIME, "hydra_users.db")
os.environ["HYDRA_AUTH_STATE_PATH"] = os.path.join(_RUNTIME, "hydra_auth_state.json")
os.environ["HYDRA_WS_TOKEN_DIR"] = os.path.join(_RUNTIME, "ws_tokens")
os.environ["HYDRA_BRAIN_JSONL"] = os.path.join(_RUNTIME, "hydra_brain.jsonl")
# After `hydra migrate`, the repo root holds a marker that sends repo-layout
# agents to the operator's live profile. Test agents must never follow it.
os.environ["HYDRA_IGNORE_STATE_MARKER"] = "1"
