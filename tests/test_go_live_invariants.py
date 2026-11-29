"""The go-live invariant check runs without the operator sqlite archive."""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_invariants_only_passes_without_history_db():
    env = os.environ.copy()
    env["HYDRA_AUTH_DB_PATH"] = os.path.join(ROOT, "tests", "_no_such_auth.db")
    result = subprocess.run(
        [sys.executable, "scripts/go_live_gates.py", "--invariants-only"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS go-live gates" in result.stdout
    assert "missing history db" not in result.stdout
