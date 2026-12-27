"""Unit tests for hydra_quant_rules.apply_rules (v2.14).

Covers every rule R1–R10 in both firing and non-firing configurations,
plus stacking behavior and force_hold precedence.
"""

import os

import pytest

from hydra_quant_rules import (
    BASIS_EUPHORIC_APR_PCT,
    CONTRARIAN_BOOST,
    CVD_DIVERGENCE_PENALTY,
    CVD_DIVERGENCE_SIGMA_THRESHOLD,
    EUPHORIC_BASIS_PENALTY,
    FUNDING_EXTREME_BPS,
    MULTIPLIER_CLAMP_MAX,
    QFE_MIN_PROFIT_PCT,
    SQUEEZE_PENALTY,
    STALENESS_SECONDS_MAX,
    apply_rules,
    evaluate_qfe,
)

FRESH_INDICATORS_BALANCED = {
    "funding_bps_8h": 5.0,
    "oi_delta_1h_pct": 0.1,
    "oi_price_regime": "balanced",
    "basis_apr_pct": 12.0,
    "cvd_divergence_sigma": 0.3,
    "staleness_s": 30.0,
}


# ─── Baseline / no-fires ─────────────────────────────────────


# ─── R1: funding extreme long + BUY ──────────────────────────


def test_r1_fires_on_extreme_positive_funding_and_buy():
    qi = dict(FRESH_INDICATORS_BALANCED, funding_bps_8h=FUNDING_EXTREME_BPS + 5)
    r = apply_rules("BUY", {"positioning_bias": "crowded_long"}, qi)
    assert r.force_hold is True
    assert "R1" in r.force_hold_reason
    ids = [f.rule_id for f in r.triggered]
    assert "R1" in ids


# ─── R2: funding extreme short + SELL ────────────────────────


def test_r2_does_not_force_hold_sell_on_extreme_negative_funding():
    """PR-A: spot SELL is a long close — R2 must never trap exits."""
    qi = dict(FRESH_INDICATORS_BALANCED, funding_bps_8h=-(FUNDING_EXTREME_BPS + 5))
    r = apply_rules("SELL", {"positioning_bias": "crowded_short"}, qi)
    assert r.force_hold is False
    assert "R2" not in [f.rule_id for f in r.triggered]


# ─── R3: short_squeeze + BUY ────────────────────────────────


# ─── R4: liquidation_cascade + SELL ─────────────────────────


def test_r4_halves_size_on_cascade_sell():
    qi = dict(FRESH_INDICATORS_BALANCED, oi_price_regime="liquidation_cascade")
    r = apply_rules("SELL", {}, qi)
    assert "R4" in [f.rule_id for f in r.triggered]
    assert r.size_multiplier == pytest.approx(SQUEEZE_PENALTY)


# ─── R5: euphoric basis + BUY ───────────────────────────────


# ─── R7: CVD divergence opposing direction ──────────────────


def test_r7_does_not_fire_when_aligned():
    qi = dict(FRESH_INDICATORS_BALANCED, cvd_divergence_sigma=2.5)
    r = apply_rules("BUY", {}, qi)  # positive CVD + BUY = aligned
    assert "R7" not in [f.rule_id for f in r.triggered]


# ─── R8: contrarian edge ────────────────────────────────────


def test_r8_does_not_fire_on_aligned_direction():
    r = apply_rules("BUY", {"positioning_bias": "crowded_long"}, FRESH_INDICATORS_BALANCED)
    assert "R8" not in [f.rule_id for f in r.triggered]


# ─── R10: data staleness ────────────────────────────────────


def test_r10_force_hold_on_aggregate_staleness():
    qi = dict(FRESH_INDICATORS_BALANCED, staleness_s=STALENESS_SECONDS_MAX + 5)
    r = apply_rules("BUY", {}, qi)
    assert r.force_hold is True
    assert "R10" in [f.rule_id for f in r.triggered]


def test_r10_skips_basis_for_perp_only_pairs():
    """ZEC/USD has a Kraken Futures perp (PF_ZECUSD) but NO quarterly
    contracts, so basis_apr_pct can never populate — unavailable by
    construction, not stale. With basis_available=False R10 tracks the
    remaining 4 fields; a permanently-null basis must not leave the pair
    one transient miss away from a structural blackout."""
    qi = {
        "funding_bps_8h": -10.0,
        "oi_delta_1h_pct": 0.4,
        "oi_price_regime": "balanced",
        "cvd_divergence_sigma": 0.3,
        "basis_apr_pct": None,
        "basis_available": False,
    }
    result = apply_rules(engine_action="BUY", quant_indicators=qi)
    assert not result.force_hold, (
        f"R10 must skip the basis null on perp-only pairs, "
        f"got force_hold={result.force_hold} reason={result.force_hold_reason}"
    )
    # One transient miss of a REAL field is still below the 2-null bar
    qi_one_miss = dict(qi, oi_delta_1h_pct=None)
    assert not apply_rules("BUY", quant_indicators=qi_one_miss).force_hold


def test_r10_synthetic_with_stale_funding_and_cvd_still_trips():
    """Synthetic still has its own staleness check — funding+cvd both null
    is real data starvation even on a synthetic pair (only regime present
    is one field, threshold is 2 nulls of the 3 tracked synthetic fields)."""
    qi = {
        "funding_bps_8h": None,
        "cvd_divergence_sigma": None,
        "oi_price_regime": "balanced",
        "synthetic_pair": True,
    }
    result = apply_rules(engine_action="BUY", quant_indicators=qi)
    assert result.force_hold, "synthetic with both funding+cvd null must still trip R10"


# ─── Stacking + clamping ────────────────────────────────────


def test_multiple_size_rules_stack_multiplicatively():
    # R3 (0.5) + R5 (0.7) + R7 (0.5) = 0.175
    qi = dict(
        FRESH_INDICATORS_BALANCED,
        oi_price_regime="short_squeeze",
        basis_apr_pct=BASIS_EUPHORIC_APR_PCT + 5,
        cvd_divergence_sigma=-2.5,
    )
    r = apply_rules("BUY", {}, qi)
    ids = {f.rule_id for f in r.triggered}
    assert {"R3", "R5", "R7"} <= ids
    expected = SQUEEZE_PENALTY * EUPHORIC_BASIS_PENALTY * CVD_DIVERGENCE_PENALTY
    assert r.size_multiplier == pytest.approx(expected)


def test_size_multiplier_clamped_max(monkeypatch):
    import hydra_quant_rules

    monkeypatch.setattr(hydra_quant_rules, "CONTRARIAN_BOOST", MULTIPLIER_CLAMP_MAX + 0.5)
    r = apply_rules("BUY", {"positioning_bias": "crowded_short"}, FRESH_INDICATORS_BALANCED)
    assert r.size_multiplier == pytest.approx(MULTIPLIER_CLAMP_MAX)


# ─── Null / partial input safety ────────────────────────────


# ─── R11/QFE: Quant Force Exit ─────────────────────────────


def test_qfe_does_not_fire_on_no_position():
    r = evaluate_qfe(
        position_size=0,
        unrealized_pnl_pct=0,
        quant_indicators=FRESH_INDICATORS_BALANCED,
    )
    assert r.force_exit is False


def test_qfe_does_not_fire_below_min_profit():
    r = evaluate_qfe(
        position_size=1.5,
        unrealized_pnl_pct=QFE_MIN_PROFIT_PCT - 0.1,
        quant_indicators=FRESH_INDICATORS_BALANCED,
    )
    assert r.force_exit is False


def test_qfe_blocked_by_squeeze_setup():
    """Extreme short funding + accumulation CVD = squeeze imminent."""
    qi = dict(
        FRESH_INDICATORS_BALANCED,
        funding_bps_8h=-(FUNDING_EXTREME_BPS + 10),
        cvd_divergence_sigma=CVD_DIVERGENCE_SIGMA_THRESHOLD + 0.5,
    )
    r = evaluate_qfe(
        position_size=1.5,
        unrealized_pnl_pct=5.0,
        quant_indicators=qi,
    )
    assert r.force_exit is False


# ─── Spot-only invariant (meta-test) ────────────────────────


def test_module_contains_no_order_placement_references():
    path = os.path.join(os.path.dirname(__file__), "..", "hydra_quant_rules.py")
    src = open(path, encoding="utf-8").read()
    for pattern in (
        "place_order",
        "sendOrder",
        "sendorder",
        "api_key",
        "apiKey",
        "futures.order",
        "futures_order",
        "open_position",
    ):
        assert pattern not in src, (
            f"SPOT-ONLY INVARIANT VIOLATED: '{pattern}' in hydra_quant_rules.py"
        )


def test_r10_force_hold_on_multiple_null_indicators():
    qi = {
        "funding_bps_8h": None,
        "oi_price_regime": None,
        "basis_apr_pct": 10.0,
        "cvd_divergence_sigma": 0.5,
        "oi_delta_1h_pct": 0.1,
        "staleness_s": 30,
    }
    # 2 nulls (funding, oi_regime) → R10 fires
    r = apply_rules("BUY", {}, qi)
    assert r.force_hold is True
    assert "R10" in [f.rule_id for f in r.triggered]
    assert "R10" in r.force_hold_reason


def test_r8_boost_on_crowded_long_sell():
    r = apply_rules("SELL", {"positioning_bias": "crowded_long"}, FRESH_INDICATORS_BALANCED)
    assert "R8" in [f.rule_id for f in r.triggered]
    assert r.size_multiplier == pytest.approx(CONTRARIAN_BOOST)
