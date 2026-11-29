"""Coinbase paper adapter. No network, no key file, and no order."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hydra_coinbase_paper import paper_order, paper_status

_PEM = "-----BEGIN EC PRIVATE KEY-----\nAAAA\n-----END EC PRIVATE KEY-----\n"
_NAME = "organizations/org/apiKeys/key"


def test_view_key_is_paper_and_does_not_echo_the_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDRA_AUTH_DB_PATH", str(tmp_path / "users.db"))
    monkeypatch.setenv("HYDRA_AUTH_STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.delenv("COINBASE_API_KEY", raising=False)
    monkeypatch.delenv("COINBASE_API_SECRET", raising=False)
    status = paper_status(_NAME, _PEM)
    assert status == {
        "exchange": "coinbase",
        "auth": "none",
        "orders": False,
        "view_key": "valid",
    }
    assert "AAAA" not in str(status)
    refused = paper_order()
    assert refused["accepted"] is False
    assert refused["exchange"] == "coinbase"


def test_kraken_key_is_not_a_coinbase_view_key():
    try:
        paper_status("abcKEY", _PEM)
    except ValueError:
        return
    raise AssertionError("a Kraken-shaped key was accepted as Coinbase")


def test_paper_status_does_not_load_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDRA_AUTH_DB_PATH", str(tmp_path / "users.db"))
    monkeypatch.setenv("HYDRA_AUTH_STATE_PATH", str(tmp_path / "state.json"))
    already = "hydra_auth" in sys.modules
    paper_status(_NAME, _PEM)
    if not already:
        assert "hydra_auth" not in sys.modules
        assert "hydra_ws_server" not in sys.modules
    assert not (tmp_path / "users.db").exists()
    assert not (tmp_path / "state.json").exists()


def test_adapter_source_has_no_network_client():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    paper = open(os.path.join(root, "hydra_coinbase_paper.py"), encoding="utf-8").read()
    key = open(os.path.join(root, "hydra_coinbase_key.py"), encoding="utf-8").read()
    for banned in ("api.coinbase.com", "urllib", "requests", "socket"):
        assert banned not in paper
        assert banned not in key
    for banned in ("hydra_ws_server", "hydra_auth"):
        assert banned not in paper
        assert banned not in key
