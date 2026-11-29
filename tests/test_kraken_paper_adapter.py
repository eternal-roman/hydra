"""Kraken paper adapter. No network and no API key."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hydra_kraken_cli import KrakenCLI


def test_paper_orders_do_not_use_auth_or_the_network(monkeypatch):
    monkeypatch.delenv("KRAKEN_API_KEY", raising=False)
    monkeypatch.delenv("KRAKEN_API_SECRET", raising=False)
    seen = []

    def fake_run(args):
        seen.append(list(args))
        return {"result": {"txid": "paper"}}

    monkeypatch.setattr(KrakenCLI, "_run", staticmethod(fake_run))
    bought = KrakenCLI.paper_buy("BTC/USD", 0.01, order_type="limit", price=100.0)
    sold = KrakenCLI.paper_sell("BTC/USD", 0.01, order_type="limit", price=101.0)
    balance = KrakenCLI.paper_balance()
    assert bought["result"]["txid"] == "paper"
    assert sold["result"]["txid"] == "paper"
    assert balance["result"]["txid"] == "paper"
    assert [call[0] for call in seen] == ["paper", "paper", "paper"]
    assert seen[0][1] == "buy" and seen[1][1] == "sell"
    assert seen[2][1] == "balance"
    flat = " ".join(" ".join(call) for call in seen)
    assert "add_order" not in flat
    assert "KRAKEN_API" not in flat
    assert "wsl" not in flat
