"""Repo gates."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from scripts.secret_file_gate import scan_source, scan_tree

# ── secret file gate ──
# The secret-file gate blocks a clear-text profile write.


ROOT = Path(__file__).resolve().parent.parent


def test_repo_does_not_write_exchange_secrets_to_a_file():
    assert scan_tree(ROOT) == []


def test_profile_write_is_rejected(tmp_path):
    path = tmp_path / "bad.py"
    source = "def write_profile_env(secret):\n    path.write_text('KRAKEN_API_SECRET=' + secret)\n"
    hits = scan_source(path, source)
    assert len(hits) == 1
    assert "write_profile_env" in hits[0]


def test_process_environment_load_is_allowed(tmp_path):
    path = tmp_path / "ok.py"
    source = (
        "import os\n"
        "def apply_saved_profile_to_environ(saved):\n"
        "    os.environ['KRAKEN_API_SECRET'] = saved['api_secret']\n"
    )
    assert scan_source(path, source) == []


def test_unrelated_file_write_is_allowed(tmp_path):
    path = tmp_path / "state.py"
    source = "def persist(state):\n    path.write_text(state)\n"
    assert scan_source(path, source) == []


# ── watermark gate ──
# watermark_gate.py: trailer fails, clean text passes.


GATE = Path(__file__).resolve().parents[1] / "scripts" / "watermark_gate.py"


def _run(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GATE), "--files", str(path), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )


def test_trailer_fails(tmp_path: Path) -> None:
    p = tmp_path / "hydra_wm_gate_trailer.txt"
    # Split so this test file itself is not a trailer hit under MULTILINE ^.
    p.write_text(
        "fix\n" + "Co-Authored-By: " + "Claude <noreply@anthropic.com>\n", encoding="utf-8"
    )
    proc = _run(p)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is False
    kinds = {h["kind"] for item in data["findings"] for h in item["hits"]}
    assert "trailer" in kinds


def test_gate_script_is_not_a_self_hit() -> None:
    proc = _run(GATE)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_clean_text_passes(tmp_path: Path) -> None:
    p = tmp_path / "hydra_wm_gate_clean.txt"
    p.write_text("hello world\n", encoding="utf-8")
    proc = _run(p)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["findings"] == []
