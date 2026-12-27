"""Unit tests for hydra_experiments (Phase 3): Experiment dataclass,
preset library, ExperimentStore CRUD + find_best + prune, sweep, compare.

Stdlib unittest; matches Phase 1/2 project style.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from hydra_backtest import make_quick_config  # noqa: E402
from hydra_experiments import (  # noqa: E402
    ComparisonReport,
    Experiment,
    ExperimentStore,
    _atomic_write_json,
    _parse_iso_utc,
    _read_tuner_params,
    _safe_pair_filename,
    build_config_from_preset,
    compare,
    load_presets,
    new_experiment,
    resolve_preset,
    run_experiment,
    sweep_experiment,
)


class _TempStoreMixin:
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hydra-exp-test-"))
        self.store = ExperimentStore(root=self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ═══════════════════════════════════════════════════════════════
# Preset library
# ═══════════════════════════════════════════════════════════════


class TestPresetLibrary(unittest.TestCase, _TempStoreMixin):
    setUp = _TempStoreMixin.setUp
    tearDown = _TempStoreMixin.tearDown

    def test_load_bootstraps_disk_copy(self):
        presets_file = self.tmp / "presets.json"
        self.assertFalse(presets_file.exists())
        presets = load_presets(store_root=self.tmp)
        self.assertTrue(presets_file.exists())
        self.assertIn("default", presets)
        self.assertIn("divergent", presets)

    def test_malformed_file_falls_back(self):
        (self.tmp / "presets.json").write_text("not valid json {]")
        presets = load_presets(store_root=self.tmp)
        self.assertIn("default", presets)  # in-code fallback
        self.assertIn("divergent", presets)

    def test_resolve_preset_unknown_raises(self):
        with self.assertRaises(KeyError):
            resolve_preset("totally-fake", ("SOL/USDC",), store_root=self.tmp)

    def test_resolve_preset_ideal_reads_tuner(self):
        # Stage a fake tuner file in a tmp tuner_search_dir
        tuner_dir = self.tmp / "tuner"
        tuner_dir.mkdir(parents=True, exist_ok=True)
        safe = _safe_pair_filename("SOL/USDC")
        (tuner_dir / f"hydra_params_{safe}.json").write_text(
            json.dumps(
                {
                    "pair": "SOL/USDC",
                    "params": {"momentum_rsi_upper": 77.5, "min_confidence_threshold": 0.68},
                }
            )
        )
        ov = resolve_preset("ideal", ("SOL/USDC",), store_root=self.tmp, tuner_search_dir=tuner_dir)
        self.assertEqual(ov["SOL/USDC"]["momentum_rsi_upper"], 77.5)

    def test_disk_overrides_in_code(self):
        (self.tmp).mkdir(parents=True, exist_ok=True)
        custom = {
            "default": {"description": "user-edited", "overrides": {"foo": 1.0}},
            "custom_new": {"description": "brand new", "overrides": {}},
        }
        _atomic_write_json(self.tmp / "presets.json", custom)
        presets = load_presets(store_root=self.tmp)
        self.assertEqual(presets["default"]["description"], "user-edited")
        self.assertIn("custom_new", presets)
        # In-code presets not in disk file are still available
        self.assertIn("divergent", presets)


# ═══════════════════════════════════════════════════════════════
# Tuner file reading
# ═══════════════════════════════════════════════════════════════


class TestReadTunerParams(unittest.TestCase, _TempStoreMixin):
    setUp = _TempStoreMixin.setUp
    tearDown = _TempStoreMixin.tearDown

    def test_missing_file_empty(self):
        self.assertEqual(_read_tuner_params("SOL/USDC", search_dir=self.tmp), {})

    def test_malformed_file_empty(self):
        safe = _safe_pair_filename("SOL/USDC")
        (self.tmp / f"hydra_params_{safe}.json").write_text("{ not json")
        self.assertEqual(_read_tuner_params("SOL/USDC", search_dir=self.tmp), {})

    def test_safe_pair_filename(self):
        self.assertEqual(_safe_pair_filename("SOL/USDC"), "SOL_USDC")
        self.assertEqual(_safe_pair_filename("BTC-EUR"), "BTC_EUR")


# ═══════════════════════════════════════════════════════════════
# build_config_from_preset
# ═══════════════════════════════════════════════════════════════


class TestBuildConfigFromPreset(unittest.TestCase, _TempStoreMixin):
    setUp = _TempStoreMixin.setUp
    tearDown = _TempStoreMixin.tearDown

    def test_extra_overrides_win(self):
        cfg, ov = build_config_from_preset(
            "divergent",
            pairs=("SOL/USDC",),
            n_candles=50,
            store_root=self.tmp,
            extra_overrides={"SOL/USDC": {"min_confidence_threshold": 0.70}},
        )
        self.assertEqual(ov["SOL/USDC"]["min_confidence_threshold"], 0.70)


# ═══════════════════════════════════════════════════════════════
# Experiment construction + round-trip
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# run_experiment
# ═══════════════════════════════════════════════════════════════


class TestRunExperiment(unittest.TestCase, _TempStoreMixin):
    setUp = _TempStoreMixin.setUp
    tearDown = _TempStoreMixin.tearDown

    def test_with_monte_carlo_populates_mc_report(self):
        from unittest.mock import patch

        cfg = make_quick_config(name="mc", n_candles=300, seed=7)
        cfg = replace(cfg, coordinator_enabled=False)
        exp = new_experiment(name="mc", config=cfg)
        with patch.dict(os.environ, {"HYDRA_HOLD_THROUGH": "0"}):
            run_experiment(exp, store=self.store, with_monte_carlo=True, mc_iter=50)
        self.assertTrue(
            any(t.get("profit") not in (None, 0.0) for t in (exp.result.trade_log or [])),
            "expected at least one closed trade with realized profit for Monte Carlo",
        )
        self.assertIsNotNone(exp.mc_report)

    def test_missing_config_raises(self):
        exp = Experiment(id="x", created_at="", name="bad")
        with self.assertRaises(ValueError):
            run_experiment(exp, store=self.store)

    def test_load_after_save_round_trips(self):
        cfg = make_quick_config(name="rs", n_candles=100, seed=2)
        cfg = replace(cfg, coordinator_enabled=False)
        exp = new_experiment(name="rs", config=cfg)
        run_experiment(exp, store=self.store)
        loaded = self.store.load(exp.id)
        self.assertEqual(loaded.id, exp.id)
        self.assertEqual(loaded.result.metrics.total_trades, exp.result.metrics.total_trades)
        self.assertEqual(loaded.status, "complete")


# ═══════════════════════════════════════════════════════════════
# ExperimentStore CRUD + query
# ═══════════════════════════════════════════════════════════════


class TestExperimentStore(unittest.TestCase, _TempStoreMixin):
    setUp = _TempStoreMixin.setUp
    tearDown = _TempStoreMixin.tearDown

    def _make_and_run(self, name: str, seed: int = 1, n_candles: int = 100, tags=None):
        cfg = make_quick_config(name=name, n_candles=n_candles, seed=seed)
        cfg = replace(cfg, coordinator_enabled=False)
        exp = new_experiment(name=name, config=cfg, tags=tags or [])
        run_experiment(exp, store=self.store)
        return exp

    def test_delete_returns_false_for_unknown(self):
        self.assertFalse(self.store.delete("no-such-id"))

    def test_list_limit(self):
        for i in range(3):
            self._make_and_run(f"x{i}")
        self.assertEqual(len(self.store.list(limit=2)), 2)

    def test_list_filter(self):
        a = self._make_and_run("a", tags=["keep"])
        self._make_and_run("b", tags=["skip"])
        listed = self.store.list(filter_fn=lambda e: "keep" in e.tags)
        self.assertEqual([e.id for e in listed], [a.id])

    def test_find_best_respects_min_trades(self):
        _e = self._make_and_run("few", n_candles=60)
        # trades likely < 50 → find_best with default threshold returns None
        self.assertIsNone(self.store.find_best(metric="sharpe", min_trades=50))
        # with min_trades=0 it returns a finite result
        best = self.store.find_best(metric="sharpe", min_trades=0)
        self.assertIsNotNone(best)

    def test_prune_by_age(self):
        # Pre-seed a file with a fake old created_at
        old = Experiment(
            id="old-1",
            created_at="2001-01-01T00:00:00Z",
            name="ancient",
        )
        self.store.save(old)
        fresh = self._make_and_run("fresh")
        removed = self.store.prune(older_than_days=365)
        self.assertEqual(removed, 1)
        self.assertFalse(self.store.exists(old.id))
        self.assertTrue(self.store.exists(fresh.id))

    def test_prune_keep_tags(self):
        old_keep = Experiment(
            id="old-keep",
            created_at="2001-01-01T00:00:00Z",
            name="old",
            tags=["prod"],
        )
        old_drop = Experiment(
            id="old-drop",
            created_at="2001-01-01T00:00:00Z",
            name="old",
            tags=[],
        )
        self.store.save(old_keep)
        self.store.save(old_drop)
        removed = self.store.prune(older_than_days=365, keep_tags=["prod"])
        self.assertEqual(removed, 1)
        self.assertTrue(self.store.exists("old-keep"))
        self.assertFalse(self.store.exists("old-drop"))

    def test_corrupt_file_is_skipped_not_fatal(self):
        # Write garbage as an experiment file; iter_experiments must tolerate it
        (self.tmp / "experiments" / "corrupt.json").write_text("not json {[")
        e = self._make_and_run("good")
        listed = self.store.list()
        self.assertEqual([x.id for x in listed], [e.id])


# ═══════════════════════════════════════════════════════════════
# sweep_experiment + compare
# ═══════════════════════════════════════════════════════════════


class TestSweep(unittest.TestCase, _TempStoreMixin):
    setUp = _TempStoreMixin.setUp
    tearDown = _TempStoreMixin.tearDown

    def test_sweep_empty_values_returns_empty(self):
        cfg = make_quick_config(name="sw-empty", n_candles=50)
        out = sweep_experiment(cfg, param="momentum_rsi_upper", values=[])
        self.assertEqual(out, [])


class TestCompare(unittest.TestCase, _TempStoreMixin):
    setUp = _TempStoreMixin.setUp
    tearDown = _TempStoreMixin.tearDown

    def _run(self, name, seed):
        cfg = make_quick_config(name=name, n_candles=120, seed=seed)
        cfg = replace(cfg, coordinator_enabled=False)
        exp = new_experiment(name=name, config=cfg)
        run_experiment(exp, store=self.store)
        return exp

    def test_compare_empty_returns_empty_report(self):
        report = compare([])
        self.assertIsInstance(report, ComparisonReport)
        self.assertEqual(report.experiments, [])
        self.assertEqual(report.rows, [])

    def test_compare_produces_winners(self):
        a = self._run("a", 1)
        b = self._run("b", 2)
        c = self._run("c", 3)
        report = compare([a, b, c])
        self.assertEqual(len(report.rows), 3)
        self.assertIn("sharpe", report.winner_per_metric)
        # Winner IDs must be members of the compared set
        for _metric, winner_id in report.winner_per_metric.items():
            self.assertIn(winner_id, [a.id, b.id, c.id])


# ═══════════════════════════════════════════════════════════════
# Utilities
# ═══════════════════════════════════════════════════════════════


class TestUtilities(unittest.TestCase):
    def test_atomic_write_strips_non_finite(self):
        # math.inf would crash json.dump by default — we serialize as null
        import math as _math

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.json"
            _atomic_write_json(p, {"a": _math.inf, "b": 1.0})
            data = json.loads(p.read_text())
            self.assertIsNone(data["a"])
            self.assertEqual(data["b"], 1.0)

    def test_parse_iso_utc_bad(self):
        self.assertIsNone(_parse_iso_utc(""))
        self.assertIsNone(_parse_iso_utc("notadate"))
