"""Path-scoped post-edit hook for Hydra (Windows-native, no bash dependency).

Runs the narrowest possible verification step based on which file was edited.
Disable for rapid iteration: set HYDRA_POSTEDIT_HOOK_DISABLED=1
"""

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", ".."))
# Path fragment -> test files under tests/.
SUITES = (
    ("hydra_engine.py", "test_trend.py test_engine.py"),
    ("hydra_companions/", "test_companion*.py"),
    ("hydra_backtest", "test_backtest_*.py"),
    ("hydra_experiments.py", "test_experiments.py"),
    ("tools/strategy_lab.py", "test_strategy_lab.py"),
)


def main():
    if os.environ.get("HYDRA_POSTEDIT_HOOK_DISABLED") == "1":
        return

    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    ti = data.get("tool_input") or {}
    filepath = ti.get("file_path") or ti.get("path") or ""
    if not filepath:
        return

    f = filepath.replace("\\", "/")

    tests = next((t for part, t in SUITES if part in f), None)
    if tests and f.endswith(".py"):
        print(f"[post-edit] {tests}")
        files = [str(p) for pat in tests.split() for p in Path(REPO_ROOT, "tests").glob(pat)]
        subprocess.run(
            [sys.executable, "-m", "pytest", *files, "-x", "-q", "--tb=short"],
            cwd=REPO_ROOT,
            timeout=60,
        )

    elif f.endswith("hydra_agent.py"):
        print("[post-edit] running execution-path harness (smoke)")
        subprocess.run(
            [sys.executable, "tests/live_harness/harness.py", "--mode", "smoke"],
            cwd=REPO_ROOT,
            timeout=60,
        )

    elif f.endswith(".py"):
        print(f"[post-edit] py_compile: {filepath}")
        subprocess.run([sys.executable, "-m", "py_compile", filepath], cwd=REPO_ROOT, timeout=15)

    elif any(f.endswith(ext) for ext in (".jsx", ".js", ".css")) and "dashboard/src/" in f:
        dashboard_dir = os.path.join(REPO_ROOT, "dashboard")
        print(f"[post-edit] eslint: {filepath}")
        subprocess.run(
            ["npx", "--no-install", "eslint", "--no-warn-ignored", filepath],
            cwd=dashboard_dir,
            timeout=30,
            shell=True,
        )


if __name__ == "__main__":
    main()
