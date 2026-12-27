"""Friction expectancy gate + fee-true accounting tests (v2.27).

Gate: a BUY whose strategy-implied expected move cannot clear
2 x round-trip friction is skipped (entries only; exits never gated;
fails open on missing indicators). Fee: confirmed fills debit
lifecycle.fee_quote from engine balance exactly once.
"""

import os
from types import SimpleNamespace

from hydra_agent import HydraAgent
from hydra_engine import HydraEngine, Signal, SignalAction, Strategy


def _engine(balance=1_000.0):
    # Rails off: suite measures friction/fee mechanics, not hold-through
    e = HydraEngine(initial_balance=balance, asset="SOL/USD", hold_through=False)
    e.prices.append(100.0)
    return e


def _buy(strategy, indicators, confidence=0.80):
    return Signal(SignalAction.BUY, confidence, "test", strategy, indicators=indicators)


def setup_function(_fn=None):
    os.environ.pop("HYDRA_FRICTION_GATE_DISABLED", None)
    os.environ.pop("HYDRA_FEE_DEDUCTION_DISABLED", None)


# ── friction gate ────────────────────────────────────────────────────────


def test_thin_mean_reversion_buy_is_skipped():
    e = _engine()
    # bb middle only 0.3% above price — under the 60m 2.0% hurdle
    sig = _buy(Strategy.MEAN_REVERSION, {"price": 100.0, "bb_middle": 100.3, "atr_pct": 2.0})
    assert e._maybe_execute(sig) is None
    assert e.friction_skips == 1
    assert e.balance == 1_000.0  # nothing committed


def test_gate_fails_open_on_missing_indicators():
    e = _engine()
    sig = _buy(Strategy.MOMENTUM, {})
    assert e._maybe_execute(sig) is not None


def test_sells_are_never_gated():
    e = _engine()
    e.position.size = 5.0
    e.position.avg_entry = 90.0
    # expected move far under the hurdle — must still exit
    sig = Signal(
        SignalAction.SELL,
        0.80,
        "test",
        Strategy.MEAN_REVERSION,
        indicators={"price": 100.0, "bb_middle": 100.1, "atr_pct": 0.05},
    )
    trade = e._maybe_execute(sig)
    assert trade is not None and trade.action == "SELL"
    assert e.friction_skips == 0


def test_kill_switch_disables_gate():
    os.environ["HYDRA_FRICTION_GATE_DISABLED"] = "1"
    try:
        e = _engine()
        sig = _buy(Strategy.MOMENTUM, {"price": 100.0, "atr_pct": 0.2})
        assert e._maybe_execute(sig) is not None
        assert e.friction_skips == 0
    finally:
        del os.environ["HYDRA_FRICTION_GATE_DISABLED"]


# ── fee-true accounting ──────────────────────────────────────────────────


def _entry(fee):
    return {"lifecycle": {"state": "FILLED", "fee_quote": fee}}


def _deduct(engine, entry):
    # _deduct_fill_fee never touches self — invoke with a dummy receiver
    HydraAgent._deduct_fill_fee(SimpleNamespace(), engine, entry)


def test_fee_debited_once():
    eng = SimpleNamespace(balance=100.0)
    entry = _entry(0.16)
    _deduct(eng, entry)
    assert abs(eng.balance - 99.84) < 1e-9
    assert entry["lifecycle"]["fee_applied"] is True
    _deduct(eng, entry)  # idempotent: revisiting must not double-debit
    assert abs(eng.balance - 99.84) < 1e-9


def test_fee_zero_or_malformed_is_noop():
    eng = SimpleNamespace(balance=100.0)
    _deduct(eng, _entry(0.0))
    _deduct(eng, _entry("not-a-number"))
    _deduct(eng, {"lifecycle": None})
    _deduct(eng, {})
    _deduct(None, _entry(0.5))
    assert eng.balance == 100.0


def test_fee_kill_switch():
    os.environ["HYDRA_FEE_DEDUCTION_DISABLED"] = "1"
    try:
        eng = SimpleNamespace(balance=100.0)
        _deduct(eng, _entry(0.16))
        assert eng.balance == 100.0
    finally:
        del os.environ["HYDRA_FEE_DEDUCTION_DISABLED"]


def test_mr_grid_missing_bb_fails_open_not_atr():
    """MR/GRID without bb_middle must fail open (None), not use ATR proxy."""
    e = _engine()
    # atr_pct alone would clear the hurdle if fallthrough existed
    sig = _buy(Strategy.MEAN_REVERSION, {"price": 100.0, "atr_pct": 1.0})
    assert e._expected_move_pct(sig, 100.0) is None
    assert e._maybe_execute(sig) is not None  # fail open


def test_realized_pnl_is_fee_true():
    agent = SimpleNamespace(
        order_journal=[
            {
                "pair": "SOL/USD",
                "side": "BUY",
                "placed_at": "1",
                "lifecycle": {
                    "state": "FILLED",
                    "vol_exec": 10.0,
                    "avg_fill_price": 100.0,
                    "fee_quote": 1.6,
                },
            },
            {
                "pair": "SOL/USD",
                "side": "SELL",
                "placed_at": "2",
                "lifecycle": {
                    "state": "FILLED",
                    "vol_exec": 10.0,
                    "avg_fill_price": 110.0,
                    "fee_quote": 1.76,
                },
            },
        ]
    )
    # Gross 100; fees 1.6+1.76 → 96.64
    pnl = HydraAgent._compute_pair_realized_pnl(agent, "SOL/USD")
    assert abs(pnl - 96.64) < 1e-9
