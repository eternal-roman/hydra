"""Unit tests for hydra_derivatives_stream.DerivativesStream.

Covers: regime classification, delta computation, snapshot lifecycle,
basis parsing, synthetic SOL/BTC derivation, and the spot-only
invariant (no order-placement imports exist in the module).
"""

import os
import subprocess
import time
from collections import deque

import pytest

from hydra_derivatives_stream import (
    FUNDING_PERIODS_PER_8H,
    DerivativesSnapshot,
    DerivativesStream,
    _absolute_to_relative_bps,
    _delta_pct,
    _maybe_float,
    _prune_before,
)

# ─── Helpers ─────────────────────────────────────────────────


def test_maybe_float_handles_none_and_strings():
    assert _maybe_float(None) is None
    assert _maybe_float("1.5") == 1.5
    assert _maybe_float(2) == 2.0
    assert _maybe_float("not-a-number") is None
    assert _maybe_float([1, 2]) is None


def test_absolute_to_relative_bps_returns_none_on_nan_or_inf():
    """Phase-1 audit catch: float('nan') passes _maybe_float and would
    propagate silently into R1/R2 (NaN comparisons always False = wrong
    'no fire'). Helper must null these before they reach the rules."""
    nan = float("nan")
    inf = float("inf")
    assert _absolute_to_relative_bps(nan, 50000.0, "BTC/USDC", "test") is None
    assert _absolute_to_relative_bps(2.5, nan, "BTC/USDC", "test") is None
    assert _absolute_to_relative_bps(inf, 50000.0, "BTC/USDC", "test") is None


def test_absolute_to_relative_bps_returns_none_when_markprice_zero():
    assert _absolute_to_relative_bps(2.5, 0.0, "BTC/USDC", "test") is None


def test_prune_before_strips_old_entries():
    hist = deque([(0.0, 1.0), (50.0, 2.0), (100.0, 3.0), (200.0, 4.0)])
    _prune_before(hist, 60.0)
    assert list(hist) == [(100.0, 3.0), (200.0, 4.0)]


# ─── Regime classifier ───────────────────────────────────────


@pytest.fixture
def stream():
    return DerivativesStream(pairs=["BTC/USDC"])


@pytest.mark.parametrize(
    "oi_delta,px_delta,expected",
    [
        (1.5, 1.0, "trend_confirm_long"),  # OI↑ + Px↑
        (1.5, -1.0, "trend_confirm_short"),  # OI↑ + Px↓
        (-1.5, 1.0, "short_squeeze"),  # OI↓ + Px↑
        (-1.5, -1.0, "liquidation_cascade"),  # OI↓ + Px↓
        (0.1, 0.1, "balanced"),  # both under threshold
        (0.1, 2.0, "balanced"),  # OI under threshold
        (2.0, 0.1, "balanced"),  # Px under threshold
        (None, 1.0, "unknown"),
        (1.0, None, "unknown"),
    ],
)
def test_classify_oi_price_regime(stream, oi_delta, px_delta, expected):
    assert stream._classify_oi_price_regime(oi_delta, px_delta) == expected


# ─── Snapshot lifecycle ──────────────────────────────────────


def test_latest_returns_none_for_unknown_pair():
    s = DerivativesStream(pairs=["BTC/USDC"])
    assert s.latest("NIGHT/USD") is None


def test_basis_available_flag_derived_from_quarterly_prefix():
    """Structural, map-driven: ZEC/USD has a perp but no quarterlies →
    basis_available=False; ETH/USD has FF quarterlies → True. Synthetic
    keeps True (its unavailability is expressed by the synthetic flag,
    which takes precedence in R10's tracked-field selection)."""
    s = DerivativesStream(pairs=["ZEC/USD", "ETH/USD", "SOL/BTC"])
    assert s.latest("ZEC/USD").basis_available is False
    assert s.latest("ZEC/USD").perp_symbol == "PF_ZECUSD"
    assert s.latest("ETH/USD").basis_available is True
    assert s.latest("ETH/USD").perp_symbol == "PF_ETHUSD"
    assert s.latest("SOL/BTC").basis_available is True


def test_oi_delta_computes_against_history(stream):
    snap = stream._snapshots["BTC/USDC"]
    base = time.time() - 3700  # slightly over 1h ago
    # Seed history: OI went from 10000 (1h ago) to 10500 (now) → +5%
    t0 = {
        "symbol": "PF_XBTUSD",
        "markPrice": "95000",
        "indexPrice": "95000",
        "fundingRate": "0",
        "fundingRatePrediction": "0",
        "openInterest": "10000",
    }
    stream._populate_from_ticker(snap, t0, base)
    t1 = {
        "symbol": "PF_XBTUSD",
        "markPrice": "95500",
        "indexPrice": "95500",
        "fundingRate": "0",
        "fundingRatePrediction": "0",
        "openInterest": "10500",
    }
    stream._populate_from_ticker(snap, t1, time.time())
    assert snap.oi_delta_1h_pct == 5.0
    assert snap.oi_price_regime == "trend_confirm_long"


def test_synthetic_sol_btc_computes_from_usd_perps(stream):
    s = DerivativesStream(pairs=["SOL/BTC"])
    snap = s._snapshots["SOL/BTC"]
    # Each leg's funding must be normalized by its own markPrice first.
    # sol: 0.015 / 150 = 1.0e-4 → 1.0 bps
    # btc: 3.0 / 60000 = 5.0e-5 → 0.5 bps
    # diff: 1.0 - 0.5 = 0.5 bps per period, x8 to the 8h basis
    sol = {"fundingRate": "0.015", "markPrice": "150.0"}
    btc = {"fundingRate": "3.0", "markPrice": "60000.0"}
    s._populate_synthetic(snap, sol, btc, time.time())
    assert snap.funding_bps_8h == pytest.approx(0.5 * FUNDING_PERIODS_PER_8H)
    # Ratio: 150 / 60000 = 0.0025
    assert snap.mark_price == 0.0025


# ─── Funding markPrice-relative + sanity clamp (v2.15.2) ────


def test_funding_uses_relative_rate_not_absolute(stream):
    """Kraken Futures PF_* returns fundingRate as absolute USD per contract
    per period, not as a decimal rate. Correct conversion to bps requires
    dividing by markPrice. Pre-fix bug: BTC at markPrice=50000 with
    fundingRate=-0.5 produced -5000 bps (firing R2 spuriously); correct
    output is -0.10 bps."""
    s = stream
    snap = DerivativesSnapshot(pair="BTC/USDC", perp_symbol="PF_XBTUSD")
    tick = {"fundingRate": -0.5, "markPrice": 50000.0, "indexPrice": 50000.0}
    s._populate_from_ticker(snap, tick, time.time())
    # (-0.5 / 50000) * 10000 = -0.10 bps per hourly period -> -0.8 bps/8h
    assert snap.funding_bps_8h == pytest.approx(-0.1 * FUNDING_PERIODS_PER_8H), (
        f"expected -0.1 bps/period x8 from (fr/mp)*10000, got {snap.funding_bps_8h}"
    )


def test_synthetic_funding_returns_none_when_either_markprice_missing(stream):
    s = DerivativesStream(pairs=["SOL/BTC"])
    snap = s._snapshots["SOL/BTC"]
    sol = {"fundingRate": -0.0036}  # no markPrice
    btc = {"fundingRate": -1.0, "markPrice": 50000.0}
    s._populate_synthetic(snap, sol, btc, time.time())
    assert snap.funding_bps_8h is None


def test_funding_clamp_catches_unexpected_magnitude(stream):
    """Defense-in-depth: even after the divide fix, if Kraken changes the
    units again, ±500 bps clamps the value to None rather than feeding R1/R2
    a poisoned signal."""
    s = stream
    snap = DerivativesSnapshot(pair="BTC/USDC", perp_symbol="PF_XBTUSD")
    # markPrice=1.0 makes (fr/mp)*10000 == fr*10000.  fr=0.06 → 600 bps.
    tick = {"fundingRate": 0.06, "markPrice": 1.0, "indexPrice": 1.0}
    s._populate_from_ticker(snap, tick, time.time())
    assert snap.funding_bps_8h is None, "out-of-band magnitude must null"


# ─── Basis parsing ───────────────────────────────────────────


def test_find_quarterly_returns_none_when_no_match(stream):
    assert stream._find_quarterly({"PF_XBTUSD": {}}, "FF_XBTUSD") is None
    assert stream._find_quarterly({}, None) is None


def test_find_quarterly_skips_expired_contracts(stream):
    """An expired dated contract that lingers in the ticker feed must
    be skipped; otherwise `_compute_basis` would annualize residual
    premium over a 1-day clamped tenor (garbage APR)."""
    import datetime

    now = datetime.datetime(2026, 6, 1, tzinfo=datetime.timezone.utc).timestamp()
    by_symbol = {
        "FF_XBTUSD_260101": {},  # expired — must be skipped
        "FF_XBTUSD_260424": {},  # expired — must be skipped
        "FF_XBTUSD_260927": {},  # first non-expired
        "FF_XBTUSD_261226": {},
    }
    assert stream._find_quarterly(by_symbol, "FF_XBTUSD", now) == "FF_XBTUSD_260927"


def test_find_quarterly_skips_malformed_suffix(stream):
    """Non-6-digit or non-numeric suffixes must not crash the parser
    and must be skipped in favor of a well-formed sibling."""
    import datetime

    now = datetime.datetime(2030, 1, 1, tzinfo=datetime.timezone.utc).timestamp()
    by_symbol = {
        "FF_XBTUSD_NEXTWK": {},  # non-numeric
        "FF_XBTUSD_12345": {},  # 5 digits
        "FF_XBTUSD_9999999": {},  # 7 digits
        "FF_XBTUSD_301301": {},  # invalid month → ValueError
        "FF_XBTUSD_300927": {},  # only valid entry
    }
    assert stream._find_quarterly(by_symbol, "FF_XBTUSD", now) == "FF_XBTUSD_300927"


def test_compute_basis_annualizes_premium(stream):
    """30 days to expiry, 2% premium ⇒ ~24.33% APR.

    v2.14.1: the fake `now` passed to `_compute_basis` is derived from
    the same anchor as the expiry suffix, so this test is independent of
    wall-clock drift (previously the test computed expiry from real
    `datetime.now()` and then passed a real `time.time()`, which drifts
    across midnight / leap-second / clock-sync jitter)."""
    snap = stream._snapshots["BTC/USDC"]
    import datetime

    # Pick a fixed anchor we fully control — avoids any real-clock dependency.
    anchor = datetime.datetime(2026, 6, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)
    expiry_dt = anchor + datetime.timedelta(days=30)
    suffix = expiry_dt.strftime("%y%m%d")
    q_symbol = f"PI_XBTUSD_{suffix}"
    perp_tick = {"markPrice": "100.0"}
    q_tick = {"markPrice": "102.0"}
    stream._compute_basis(snap, perp_tick, q_tick, q_symbol, anchor.timestamp())
    # Expected: (102 - 100) / 100 = 0.02 → 0.02 * 365/30 * 100 ≈ 24.33%
    assert snap.basis_apr_pct is not None
    assert 23.0 < snap.basis_apr_pct < 26.0


# ─── Spot-only invariant (meta-test) ─────────────────────────


def test_module_contains_no_order_placement_calls():
    """Verifies the hard invariant: hydra_derivatives_stream.py must
    never place orders on Kraken Futures. We grep the source for any
    order-placement call patterns that would indicate a bug."""
    path = os.path.join(os.path.dirname(__file__), "..", "hydra_derivatives_stream.py")
    src = open(path, encoding="utf-8").read()
    forbidden_patterns = [
        "sendOrder",
        "sendorder",
        "api_key",  # no auth credentials belong here
        "apiKey",
        "Authent",
        "editOrder",
        "cancelOrder",
        "/sendorder",
        "/sendOrder",
    ]
    for pat in forbidden_patterns:
        assert pat not in src, (
            f"SPOT-ONLY INVARIANT VIOLATED: '{pat}' appears in "
            f"hydra_derivatives_stream.py. This module must stay read-only."
        )


# ─── Fetch failure-mode logging ──────────────────────────────


def test_fetch_tickers_logs_timeout_distinctly(stream, monkeypatch, capsys):
    s = stream

    def fake_run(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="kraken", timeout=10)

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = s._fetch_tickers()
    assert result == []
    err = capsys.readouterr().err
    assert "timeout" in err.lower(), f"expected timeout-labelled warning, got: {err!r}"


def test_fetch_tickers_logs_json_error_distinctly(stream, monkeypatch, capsys):
    s = stream

    class FakeResult:
        stdout = "not json{{"
        stderr = ""

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: FakeResult())
    result = s._fetch_tickers()
    assert result == []
    err = capsys.readouterr().err
    assert "json" in err.lower(), f"expected json-labelled warning, got: {err!r}"


def test_fetch_tickers_logs_oserror_distinctly(stream, monkeypatch, capsys):
    s = stream

    def fake_run(*a, **kw):
        raise OSError("WSL not available")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = s._fetch_tickers()
    assert result == []
    err = capsys.readouterr().err
    assert "oserror" in err.lower() or "wsl" in err.lower()


# ─── v2.18.0: snapshot() / restore() round-trip ─────────────


def test_snapshot_roundtrip_rehydrates_history(stream):
    """Round-trip: seed deques, snapshot, restore into fresh stream,
    assert `_delta_pct` returns the same value either side."""
    sym = "PF_XBTUSD"
    now = 1_000_000.0
    samples_oi = [(now - 3600, 1000.0), (now - 1800, 1100.0), (now - 60, 1200.0)]
    samples_px = [(now - 3600, 100.0), (now - 1800, 105.0), (now - 60, 110.0)]
    stream._oi_history[sym] = deque(samples_oi)
    stream._price_history[sym] = deque(samples_px)

    snap = stream.snapshot()
    assert "oi_history" in snap and "price_history" in snap
    assert snap["oi_history"][sym] == [[t, v] for t, v in samples_oi]

    fresh = DerivativesStream(pairs=["BTC/USDC"])
    fresh.restore(snap, now=now)
    # _delta_pct over the 1h window should match pre-snapshot
    before = _delta_pct(stream._oi_history[sym], now - 3600, 1200.0)
    after = _delta_pct(fresh._oi_history[sym], now - 3600, 1200.0)
    assert before == after
    assert after is not None and after > 0


def test_restore_skips_when_history_stale(stream):
    """Gate: newest persisted sample older than MAX_RESTORE_GAP_S →
    drop the history for that symbol, preserving the "don't lie"
    invariant after long downtime."""
    sym = "PF_XBTUSD"
    now = 1_000_000.0
    stale_newest = now - (stream.MAX_RESTORE_GAP_S + 60)
    snap = {
        "oi_history": {sym: [[stale_newest - 600, 1000.0], [stale_newest, 1100.0]]},
        "price_history": {},
    }
    stream.restore(snap, now=now)
    assert sym not in stream._oi_history or len(stream._oi_history[sym]) == 0


def test_restore_merges_without_duplicating_concurrent_samples(stream):
    """Merge semantics: a sample the polling thread collected at the
    same timestamp as a persisted sample must appear exactly once."""
    sym = "PF_XBTUSD"
    now = 1_000_000.0
    shared_ts = now - 120
    stream._oi_history[sym] = deque([(shared_ts, 999.0), (now - 30, 1300.0)])
    snap = {
        "oi_history": {sym: [[now - 600, 800.0], [shared_ts, 1000.0]]},
        "price_history": {},
    }
    stream.restore(snap, now=now)
    timestamps = [t for t, _ in stream._oi_history[sym]]
    assert timestamps == sorted(timestamps)
    assert timestamps.count(shared_ts) == 1
    # New (older) sample from the snapshot merged in
    assert any(t == now - 600 for t, _ in stream._oi_history[sym])
    # Newer live sample preserved
    assert any(t == now - 30 for t, _ in stream._oi_history[sym])


def test_restore_handles_missing_and_malformed_inputs(stream):
    """Fail-soft: None, empty dict, wrong field types, non-numeric
    sample values must all be silently ignored without raising."""
    stream.restore(None)
    stream.restore({})
    stream.restore({"oi_history": "not a dict", "price_history": None})
    stream.restore({"oi_history": {"PF_XBTUSD": [["bad", "values"]]}})
    # All no-ops; no exceptions, deques remain untouched
    assert stream._oi_history == {} or all(len(dq) == 0 for dq in stream._oi_history.values())


def test_8h_sanity_bound_applies_after_scaling(stream):
    """±500 bps/8h is the documented sanity band; 70 bps/hour = 560 bps/8h."""
    snap = DerivativesSnapshot(pair="BTC/USDC", perp_symbol="PF_XBTUSD")
    tick = {"fundingRate": 350.0, "markPrice": 50000.0, "indexPrice": 50000.0}
    stream._populate_from_ticker(snap, tick, time.time())
    assert snap.funding_bps_8h is None


def test_funding_predicted_also_relative(stream):
    s = stream
    snap = DerivativesSnapshot(pair="BTC/USDC", perp_symbol="PF_XBTUSD")
    tick = {
        "fundingRate": 0.0,
        "fundingRatePrediction": -1.0,
        "markPrice": 50000.0,
        "indexPrice": 50000.0,
    }
    s._populate_from_ticker(snap, tick, time.time())
    # (-1.0 / 50000) * 10000 = -0.2 bps per period -> -1.6 bps/8h
    assert snap.funding_predicted_bps == pytest.approx(-0.2 * FUNDING_PERIODS_PER_8H)
