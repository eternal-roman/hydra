"""The secret-file gate blocks a clear-text profile write."""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.secret_file_gate import scan_source, scan_tree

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
