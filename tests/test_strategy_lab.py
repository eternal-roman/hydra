"""The strategy lab: a lucky, leaky or repeated idea must not pass."""

import json
import math
import random

import pytest

from tools import strategy_lab as lab


def bars(seed, n=900, drift=0.0):
    rng, px, out = random.Random(seed), 100.0, []
    for i in range(n):
        o = px
        px *= math.exp(drift + rng.gauss(0, 0.03))
        out.append(lab.Bar(18_000 + i, o, max(o, px), min(o, px), px, 1.0))
    return out


@pytest.fixture(scope="module")
def tape():
    return {c: bars(i) for i, c in enumerate(lab.DESIGN + lab.HELD_OUT)}


def oracle(b):
    """Knows tomorrow: profitable, and a leak."""
    return [float(i + 2 < len(b) and b[i + 2].open > b[i + 1].open) for i in range(len(b))]


def test_an_idea_that_reads_the_future_fails_however_much_it_earns(tape):
    result = lab.judge(oracle, tape)
    assert result["held_out"]["cagr_pct"] > 50
    assert result["checks"]["beats the live rule on held-out coins, not by luck"]
    assert not result["checks"]["uses only past bars"]
    assert result["verdict"] == "FAIL"
    assert not any(lab.leaks(f, tape["BTC"]) for f in lab.IDEAS.values())


def test_the_live_rule_does_not_beat_itself_and_tries_raise_the_bar(tape):
    result = lab.judge(lab.trend, tape, tries=4)
    assert result["verdict"] == "FAIL" and result["alpha"] == 0.01
    assert result["held_out"] == result["live_rule"]


def test_returns_fill_at_the_next_open_and_pay_both_sides():
    flat = [lab.Bar(i, 100.0, 100.0, 100.0, 100.0, 1.0) for i in range(lab.WARMUP + 6)]
    k = lab.WARMUP
    wish = [0.0] * k + [1.0, 1.0, 1.0, 0.0, 0.0, 0.0]
    r = lab.daily_returns(flat, wish)
    # Decided at close k, filled at open k+1; sold at open k+4.
    assert [d for d, x in r.items() if x] == [k + 1, k + 4]
    assert r[k + 1] == pytest.approx(-lab.CAP * lab.COST)
    assert sum(r.values()) == pytest.approx(-2 * lab.CAP * lab.COST, rel=0.01)


def test_idle_cash_earns_the_rate_and_only_idle_cash_does():
    flat = [lab.Bar(i, 100.0, 100.0, 100.0, 100.0, 1.0) for i in range(lab.WARMUP + 9)]
    rate = 0.0002
    out, half = (
        lab.daily_returns(flat, [w] * len(flat), cost=0.0, cap=0.5, interest=lambda day: rate)
        for w in (0.0, 1.0)
    )
    assert list(out.values()) == pytest.approx([rate] * len(out))
    assert list(half.values())[-1] == pytest.approx(rate / 2, rel=0.01)
    bills = lab.tbills()  # the pinned file: percent a year in, a day's return out
    assert bills(17_379) == pytest.approx(1.01 / 36500)  # 2017-08-01
    assert bills(99_999) == bills(20_760)  # past the file, its last month


def test_a_reused_ticker_is_two_coins_and_a_crash_is_one():
    def run(start, *closes):
        opens = (closes[0], *closes)
        return [lab.Bar(start + i, o, o, c, c, 1.0) for i, (o, c) in enumerate(zip(opens, closes))]

    old, relisted = run(100, 80.0, 1.0, 0.0001), run(120, 0.0001, 5.0)
    assert lab.split(old + relisted) == [old, relisted]
    renamed = run(103, 0.1, 0.1)  # 1,000 old for 1 new, no gap
    assert lab.split(old + renamed) == [old, renamed]


def test_a_judged_idea_is_recorded_and_not_run_again(tape, tmp_path, monkeypatch, capsys):
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(lab, "load_ledger", lambda path=ledger: _read(path))
    monkeypatch.setattr(lab, "record", lambda n, f, r, _w=lab.record: _w(n, f, r, ledger))
    monkeypatch.setattr(lab, "fetch", lambda coin: tape[coin])
    assert lab.main(["test", "hold"]) == 0
    monkeypatch.setattr(lab, "fetch", lambda coin: pytest.fail("ran a judged idea again"))
    assert lab.main(["test", "hold"]) == 1
    assert "Not run again" in capsys.readouterr().out
    assert [e["idea"] for e in json.loads(ledger.read_text())] == ["hold"]


def _read(path):
    return json.loads(path.read_text()) if path.exists() else []


def test_review_reports_what_live_fills_cost():
    def row(side, decided, fill, fee, state="FILLED", paper=False, vol=1.0):
        return {
            "pair": "BTC/USD",
            "side": side,
            "intent": {"daily_close": decided, "limit_price": fill, "paper": paper},
            "lifecycle": {
                "state": state,
                "vol_exec": vol,
                "avg_fill_price": fill,
                "fee_quote": fee,
            },
        }

    lines = lab.review(
        [
            row("BUY", 100.0, 100.0, 0.4),
            row("SELL", 100.0, 99.0, 0.4),  # sold 1% lower than decided
            row("BUY", 100.0, 100.0, 9.0, paper=True),
            row("BUY", 100.0, None, None, state="CANCELLED_UNFILLED", vol=0),
        ]
    )
    assert lines[0].startswith("1 live orders")
    assert "2 fills, 40 bps fee + 50 bps slippage; above" in lines[1]
