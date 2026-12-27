"""Unit tests for hydra_backtest_metrics (Phase 2): bootstrap CI, Monte
Carlo block bootstrap, and walk-forward.

Stdlib-only (unittest) to match Phase 1 + project convention.
"""

from __future__ import annotations

import random
import unittest

from hydra_backtest import make_quick_config  # noqa: E402
from hydra_backtest_metrics import (  # noqa: E402
    ListCandleSource,
    _block_bootstrap_sample,
    _max_dd_from_equity,
    _percentile,
    _profit_factor,
    _returns_from_profits,
    _sharpe_from_returns,
    annualization_factor,
    bootstrap_ci,
    monte_carlo_resample,
    walk_forward,
)

# ═══════════════════════════════════════════════════════════════
# Annualization / helper math
# ═══════════════════════════════════════════════════════════════


class TestAnnualizationFactor(unittest.TestCase):
    def test_zero_raises(self):
        with self.assertRaises(ValueError):
            annualization_factor(0)


class TestPercentile(unittest.TestCase):
    def test_empty_returns_zero(self):
        self.assertEqual(_percentile([], 0.5), 0.0)

    def test_single_value(self):
        self.assertEqual(_percentile([7.0], 0.5), 7.0)

    def test_median_of_1to5(self):
        vals = [1.0, 2.0, 3.0, 4.0, 5.0]
        self.assertAlmostEqual(_percentile(vals, 0.5), 3.0, places=9)


# ═══════════════════════════════════════════════════════════════
# Bootstrap CI
# ═══════════════════════════════════════════════════════════════


class TestBootstrapCI(unittest.TestCase):
    def test_empty_returns_zero_tuple(self):
        self.assertEqual(bootstrap_ci([]), (0.0, 0.0))

    def test_single_value_degenerate(self):
        lo, hi = bootstrap_ci([5.0])
        self.assertEqual((lo, hi), (5.0, 5.0))

    def test_ci_invalid_bounds_raises(self):
        with self.assertRaises(ValueError):
            bootstrap_ci([1.0, 2.0, 3.0], ci=1.5)
        with self.assertRaises(ValueError):
            bootstrap_ci([1.0, 2.0, 3.0], ci=0.0)

    def test_positive_mean_ci_around_positive(self):
        vals = [1.0 + i * 0.1 for i in range(50)]  # positive values
        lo, hi = bootstrap_ci(vals, n_iter=500, seed=3)
        self.assertGreater(lo, 0.0)
        self.assertGreater(hi, lo)


# ═══════════════════════════════════════════════════════════════
# Block bootstrap + MC resample internals
# ═══════════════════════════════════════════════════════════════


class TestBlockBootstrap(unittest.TestCase):
    def test_empty_input(self):
        self.assertEqual(_block_bootstrap_sample([], 20, random.Random(1)), [])

    def test_every_trade_is_equally_likely(self):
        """Non-circular starts drew middle trades up to 16x as often as the
        first and last, so the resample forgot the edges of the history."""
        n = 30
        profits = list(range(n))
        counts = [0] * n
        rng = random.Random(7)
        for _ in range(3000):
            for v in _block_bootstrap_sample(profits, 20, rng):
                counts[v] += 1
        self.assertLess(max(counts) / min(counts), 1.25)

    def test_null_ci_excludes_zero_near_the_nominal_rate(self):
        """Zero-edge trades: the 95% CI's lower bound should clear zero about
        2.5% of the time. The old sampler did so 26% of the time at n=25."""
        hits = 0
        trials = 160
        for t in range(trials):
            r = random.Random(500 + t)
            profits = [r.gauss(0.0, 1.0) for _ in range(25)]
            rep = monte_carlo_resample(profits, n_iter=200, block_len=20, seed=t)
            hits += rep.total_return_ci.lower > 0
        self.assertLess(hits / trials, 0.08)


class TestReturnsHelpers(unittest.TestCase):
    def test_returns_negative_equity_safe(self):
        # Trade wipes out balance then recovers — prev≤0 protection
        equity, returns = _returns_from_profits([-200.0, 50.0], starting_equity=100.0)
        self.assertEqual(returns[1], 0.0)  # prev was -100 → divide-by-zero guard → 0

    def test_sharpe_flat_is_zero(self):
        self.assertEqual(_sharpe_from_returns([0.0] * 10, annualization_factor(15)), 0.0)

    def test_sharpe_varying_positive_is_positive(self):
        returns = [0.01 + (i % 3) * 0.001 for i in range(50)]
        self.assertGreater(_sharpe_from_returns(returns, annualization_factor(15)), 0.0)

    def test_max_dd_peak_trough(self):
        equity = [100, 120, 100, 60, 80]
        # peak 120 trough 60 → 50%
        self.assertAlmostEqual(_max_dd_from_equity(equity), 50.0, places=2)

    def test_profit_factor_empty(self):
        self.assertEqual(_profit_factor([]), 0.0)


# ═══════════════════════════════════════════════════════════════
# Monte Carlo resample
# ═══════════════════════════════════════════════════════════════


class TestMonteCarloResample(unittest.TestCase):
    def test_empty_input(self):
        r = monte_carlo_resample([])
        self.assertEqual(r.n_iter, 0)
        self.assertEqual(r.sharpe_ci.mean, 0.0)


# ═══════════════════════════════════════════════════════════════
# ListCandleSource + walk_forward
# ═══════════════════════════════════════════════════════════════


class TestListCandleSource(unittest.TestCase):
    def test_describe_has_counts(self):
        from hydra_engine import Candle

        c = [Candle(1, 2, 0.5, 1.5, 10.0, 0.0)]
        src = ListCandleSource({"X": c}, label="unit")
        d = src.describe()
        self.assertEqual(d["kind"], "list")
        self.assertEqual(d["label"], "unit")
        self.assertEqual(d["counts"], {"X": 1})


class TestWalkForward(unittest.TestCase):
    def test_invalid_n_windows_raises(self):
        cfg = make_quick_config(name="wf-bad", n_candles=100)
        with self.assertRaises(ValueError):
            walk_forward(cfg, n_windows=0)

    def test_invalid_pcts_raises(self):
        cfg = make_quick_config(name="wf-bad", n_candles=100)
        with self.assertRaises(ValueError):
            walk_forward(cfg, train_pct=0.0, test_pct=0.4)
        with self.assertRaises(ValueError):
            walk_forward(cfg, train_pct=0.6, test_pct=2.0)

    def test_windows_distinct_at_default_pcts(self):
        """train+test == 1.0 (the default) previously collapsed every window
        to the identical slice — zero variance reported as fake perfect
        stability. Test segments must be distinct and non-overlapping."""
        cfg = make_quick_config(name="wf-distinct", n_candles=400, seed=7)
        from dataclasses import replace

        cfg = replace(cfg, coordinator_enabled=False)
        rep = walk_forward(cfg, train_pct=0.6, test_pct=0.4, n_windows=4)
        spans = [(s.candles_start, s.candles_end) for s in rep.slices]
        starts = [s.candles_start for s in rep.slices]
        self.assertEqual(len(set(spans)), 4, f"identical windows: {spans}")
        # Consecutive test segments must not overlap (step == test size)
        for (s1, e1), (s2, _e2) in zip(spans, spans[1:]):
            self.assertGreaterEqual(s2, e1, f"overlapping tests: {spans}")
        self.assertEqual(starts, sorted(starts))
