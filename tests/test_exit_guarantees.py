"""PR-A exit path hard guarantees (remediation plan G1).

A2: SELL does not require min_confidence (entries still do)
A3: DEFENSIVE SELL at RSI~41 is executable when position open
A4: R2 never force_holds spot SELL; may block BUY into capitulation
A5: QFE fee-aware 1.0% floor; LLM crowded_short alone does not veto
"""

from __future__ import annotations

import pytest

from hydra_engine import (
    HydraEngine,
    SignalAction,
    SignalGenerator,
)
from hydra_quant_rules import (
    FUNDING_EXTREME_BPS,
    QFE_MIN_PROFIT_PCT,
    apply_rules,
    evaluate_qfe,
)


@pytest.fixture(autouse=True)
def _rails_off(monkeypatch):
    """Exit-path unit tests exercise raw execute_signal, not product rails."""
    monkeypatch.setenv("HYDRA_HOLD_THROUGH", "0")


FRESH = {
    "funding_bps_8h": 10.0,
    "oi_delta_1h_pct": 0.5,
    "basis_apr_pct": 8.0,
    "oi_price_regime": "balanced",
    "staleness_s": 5.0,
    "cvd_divergence_sigma": 0.1,
}


def _seeded(balance: float = 100.0, asset: str = "SOL/USD") -> HydraEngine:
    # candle_interval pinned: these tests exercise confidence/halt gates,
    # not the timeframe-aware friction hurdle (2.0% at the 60m default
    # would skip the boundary BUY this file asserts on).
    eng = HydraEngine(
        initial_balance=balance,
        asset=asset,
        hold_through=False,
        candle_interval=15,
    )
    eng.maker_fee_bps = 16.0
    for i in range(60):
        px = 100.0 + (i % 5) * 0.1
        eng.ingest_candle(
            {
                "open": px,
                "high": px + 0.5,
                "low": px - 0.5,
                "close": px,
                "volume": 100.0,
                "timestamp": float(1_700_000_000 + i * 300),
            }
        )
    return eng


# ─── A1: halt allows SELL, blocks BUY ─────────────────────────


class TestHaltedAllowsSellBlocksBuy:
    def test_nonpositive_price_does_not_liquidate(self):
        eng = _seeded()
        eng.hold_through = False
        eng.position.size = 0.1
        eng.position.avg_entry = 100_000.0
        eng.balance = 0.0
        eng.prices.append(0.0)
        t = eng.execute_signal("SELL", 0.9, "bad print", "DEFENSIVE")
        assert t is None
        assert eng.position.size == 0.1
        assert eng.balance == 0.0
        before = len(eng.prices)
        eng.ingest_candle(
            {
                "open": 0,
                "high": 0,
                "low": 0,
                "close": 0,
                "volume": 1,
                "timestamp": 1_800_000_000,
            }
        )
        assert len(eng.prices) == before


# ─── A2: SELL ignores min_confidence ──────────────────────────


class TestSellIgnoresMinConfidence:
    def test_soft_sell_executes_below_min_confidence(self):
        eng = _seeded()
        eng.position.size = 0.5
        eng.position.avg_entry = 100.0
        assert eng.sizer.min_confidence == 0.65
        t = eng.execute_signal("SELL", 0.51, "defensive soft", "DEFENSIVE")
        assert t is not None
        assert eng.position.size == 0.0

    def test_buy_still_requires_min_confidence(self):
        eng = _seeded()
        t = eng.execute_signal("BUY", 0.60, "weak", "MOMENTUM")
        assert t is None
        assert eng.position.size == 0.0

    def test_buy_at_min_confidence_still_works(self):
        eng = _seeded(1000.0)
        t = eng.execute_signal("BUY", 0.65, "threshold", "MOMENTUM")
        assert t is not None
        assert eng.position.size > 0


# ─── A3: DEFENSIVE conf curve executable near RSI 40 ──────────


class TestDefensiveSellCurve:
    def test_defensive_sell_conf_at_rsi_41_at_least_min_or_executable(self):
        """Either conf ≥ 0.65 at RSI 41, or engine executes soft SELL (A2)."""
        # Synthetic indicators path: call _defensive directly
        indicators = {"rsi": 41.0, "price": 100.0}
        ctx = type("C", (), {"volume_ratio": 1.0})()
        sig = SignalGenerator._defensive(41.0, 100.0, indicators, ctx)
        assert sig.action == SignalAction.SELL
        # With A2, conf may stay soft; execution must still work
        eng = _seeded()
        eng.position.size = 0.5
        eng.position.avg_entry = 100.0
        t = eng.execute_signal(
            "SELL",
            sig.confidence,
            sig.reason,
            "DEFENSIVE",
        )
        assert t is not None, f"DEFENSIVE SELL at RSI 41 conf={sig.confidence} must execute"


# ─── A4: R2 does not block spot SELL ──────────────────────────


class TestR2SpotLongExit:
    def test_r2_does_not_force_hold_sell_on_extreme_neg_funding(self):
        qi = dict(FRESH, funding_bps_8h=-(FUNDING_EXTREME_BPS + 10))
        r = apply_rules("SELL", {"positioning_bias": "crowded_short"}, qi)
        assert r.force_hold is False, f"R2 must not trap spot long exits: {r.force_hold_reason}"
        assert "R2" not in [f.rule_id for f in r.triggered if f.effect == "force_hold"]

    def test_r2_blocks_buy_into_capitulation(self):
        """Repurposed R2: extreme negative funding + BUY = bounce-chase guard."""
        qi = dict(FRESH, funding_bps_8h=-(FUNDING_EXTREME_BPS + 10))
        r = apply_rules("BUY", {}, qi)
        assert r.force_hold is True
        assert any(f.rule_id == "R2" for f in r.triggered)


# ─── A5: QFE floor + crowded_short alone ──────────────────────


class TestQfeFeeAwareFloor:
    def test_qfe_min_profit_is_at_least_one_pct(self):
        assert QFE_MIN_PROFIT_PCT >= 1.0

    def test_qfe_does_not_fire_at_0_6_pct(self):
        r = evaluate_qfe(
            position_size=1.0,
            unrealized_pnl_pct=0.6,
            quant_indicators=FRESH,
            positioning_bias="balanced",
        )
        assert r.force_exit is False

    def test_qfe_fires_above_the_floor(self):
        r = evaluate_qfe(
            position_size=1.0,
            unrealized_pnl_pct=QFE_MIN_PROFIT_PCT + 0.1,
            quant_indicators=FRESH,
            positioning_bias="balanced",
        )
        assert r.force_exit is True

    def test_crowded_short_alone_does_not_veto_qfe(self):
        """LLM bias alone must not hard-block; need deterministic OI squeeze."""
        r = evaluate_qfe(
            position_size=1.0,
            unrealized_pnl_pct=5.0,
            quant_indicators=FRESH,  # oi_price_regime balanced
            positioning_bias="crowded_short",
        )
        assert r.force_exit is True

    def test_crowded_short_plus_squeeze_regime_still_blocks(self):
        qi = dict(FRESH, oi_price_regime="short_squeeze")
        r = evaluate_qfe(
            position_size=1.0,
            unrealized_pnl_pct=5.0,
            quant_indicators=qi,
            positioning_bias="crowded_short",
        )
        assert r.force_exit is False


class TestNonTradableEngineCanStillExit:
    """A6: `tradable=False` blocks entries, never a flatten.

    `tradable` is derived from the QUOTE balance (do we hold the currency
    that funds this pair's orders). A SELL spends the BASE we already hold,
    so gating exits on it stranded inventory with no way out: the bridge in
    exit_only drain mode, or a satellite whose quote pool emptied while
    holding the base. The engine circuit breaker is also suppressed while
    not tradable, so nothing else would have forced the flatten.
    """

    def test_sell_executes_when_not_tradable_with_inventory(self):
        eng = _seeded()
        # Seed inventory directly (file convention) - the entry gates are
        # not under test here, the exit path is.
        eng.position.size = 0.5
        eng.position.avg_entry = 100.0
        held = eng.position.size

        eng.tradable = False
        trade = eng.execute_signal("SELL", 0.99, "flatten", "DEFENSIVE")
        assert trade is not None, "non-tradable engine must still flatten"
        assert trade.action == "SELL"
        assert eng.position.size == pytest.approx(0.0)
        assert trade.amount == pytest.approx(held)

    def test_buy_still_refused_when_not_tradable(self):
        eng = _seeded()
        eng.tradable = False
        trade = eng.execute_signal("BUY", 0.99, "entry", "MOMENTUM")
        assert trade is None
        assert eng.position.size == 0.0

    def test_sell_refused_when_not_tradable_and_flat(self):
        """No inventory means nothing to exit - stays refused."""
        eng = _seeded()
        eng.tradable = False
        trade = eng.execute_signal("SELL", 0.99, "flatten", "DEFENSIVE")
        assert trade is None
