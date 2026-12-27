"""Engine."""

from __future__ import annotations

import json
import math
import os
import pathlib
import random

import pytest

from hydra_engine import (
    SIZING_COMPETITION,
    SIZING_CONSERVATIVE,
    Candle,
    HydraEngine,
    Indicators,
    PositionSizer,
    Regime,
    RegimeDetector,
    Signal,
    SignalAction,
    SignalGenerator,
    Strategy,
)
from hydra_tuner import DEFAULT_PARAMS, PARAM_BOUNDS, load_params, params_path, reset_params

# ── engine ──
# HYDRA Engine Test Suite


try:  # pragma: no cover - trivial import shim
    import pytest as _pytest

    # Under pytest, the skip signal MUST be pytest's own exception type.
    # This module previously defined a bare `class SkipTest(Exception)`, which
    # its own run_tests() runner catches and reports as SKIP — but pytest does
    # not recognise, so it surfaced as a hard FAILURE. The two runners then
    # disagreed about the same source tree: `python tests/test_engine.py`
    # (what several CI steps invoke) reported success while `pytest tests/`
    # reported 8 failures, purely because the optional anthropic/openai SDKs
    # resolve differently for the `pytest` console script's interpreter than
    # for `python`. A missing OPTIONAL dependency must skip, not fail, under
    # either runner.
    SkipTest = _pytest.skip.Exception
except ImportError:  # pytest absent — standalone runner path

    class SkipTest(Exception):
        """Raised to skip a test (e.g. missing optional dependency)."""

        pass


# ═══════════════════════════════════════════════════════════════
# HELPER: generate synthetic price data
# ═══════════════════════════════════════════════════════════════


def make_candles(prices):
    """Build Candle objects from a price list."""
    candles = []
    for i, p in enumerate(prices):
        candles.append(
            Candle(
                open=p - 0.5,
                high=p + 1.0,
                low=p - 1.0,
                close=p,
                volume=100.0,
                timestamp=float(i),
            )
        )
    return candles


def make_trending_down(n=100):
    """Prices that trend downward steadily."""
    return [200.0 - i * 0.5 for i in range(n)]


def make_ranging(n=100):
    """Prices that oscillate in a tight range."""
    import math as m

    return [100.0 + 2.0 * m.sin(i * 0.3) for i in range(n)]


# ═══════════════════════════════════════════════════════════════
# 1. INDICATOR TESTS
# ═══════════════════════════════════════════════════════════════


class TestRSI:
    def test_flat(self):
        prices = [100.0] * 50
        rsi = Indicators.rsi(prices)
        assert rsi == 50.0  # no movement = neutral


class TestBollingerBands:
    def test_basic(self):
        prices = make_ranging(30)
        bb = Indicators.bollinger_bands(prices)
        assert bb["upper"] > bb["middle"] > bb["lower"]
        assert bb["width"] > 0


# ═══════════════════════════════════════════════════════════════
# 2. REGIME DETECTION TESTS
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# 3. SIGNAL GENERATION TESTS
# ═══════════════════════════════════════════════════════════════


class TestSignalGeneration:
    def test_warmup_hold(self):
        """Ten closes are enough to publish a reading. MACD is still zero,
        so momentum holds, and the reading is not a blank warmup."""
        prices = [100.0] * 10
        candles = make_candles(prices)
        signal = SignalGenerator.generate(Strategy.MOMENTUM, prices, candles)
        assert signal.action == SignalAction.HOLD
        assert signal.confidence > 0.0
        assert "rsi" in signal.indicators

    def test_all_signals_have_indicators(self):
        prices = make_ranging(60)
        candles = make_candles(prices)
        for strat in Strategy:
            signal = SignalGenerator.generate(strat, prices, candles)
            assert "rsi" in signal.indicators
            assert "macd_histogram" in signal.indicators
            assert "bb_upper" in signal.indicators

    def test_defensive_buy_scales_with_rsi(self):
        """DEFENSIVE BUY confidence scales with RSI severity, starts at 0.50."""
        prices = make_trending_down(60)
        prices[-1] = prices[-1] - 50  # extreme oversold
        candles = make_candles(prices)
        signal = SignalGenerator.generate(Strategy.DEFENSIVE, prices, candles)
        assert signal.action == SignalAction.BUY
        # Confidence should be >= 0.50 (meets competition threshold) and <= 0.75
        assert 0.50 <= signal.confidence <= 0.75, f"Got {signal.confidence}"


# ═══════════════════════════════════════════════════════════════
# 4. POSITION SIZING TESTS
# ═══════════════════════════════════════════════════════════════


class TestPositionSizer:
    def setup(self):
        self.conservative = PositionSizer(**SIZING_CONSERVATIVE)
        self.competition = PositionSizer(**SIZING_COMPETITION)

    def test_max_position_cap(self):
        self.setup()
        size = self.conservative.calculate(0.99, 10000, 100.0, "SOL/USDC")
        value = size * 100.0
        assert value <= 10000 * 0.30

    def test_min_trade_value(self):
        self.setup()
        # High confidence passes threshold, but $1 balance cannot meet SOL/USDC min order value
        size = self.conservative.calculate(0.85, 1.0, 100.0, "SOL/USDC")
        assert size == 0.0

    def test_zero_price(self):
        self.setup()
        size = self.conservative.calculate(0.8, 10000, 0.0)
        assert size == 0.0

    # ─── Competition mode tests ───


# ═══════════════════════════════════════════════════════════════
# 5. ENGINE INTEGRATION TESTS
# ═══════════════════════════════════════════════════════════════


class TestHydraEngine:
    def test_candle_deduplication(self):
        """Duplicate timestamps update in place instead of appending."""
        engine = HydraEngine(initial_balance=10000, asset="SOL/USDC")
        engine.ingest_candle(
            {"open": 100, "high": 101, "low": 99, "close": 100, "volume": 50, "timestamp": 1000.0}
        )
        assert len(engine.candles) == 1
        assert engine.prices[-1] == 100
        # Same timestamp, different close — should update, not append
        engine.ingest_candle(
            {"open": 100, "high": 102, "low": 98, "close": 105, "volume": 80, "timestamp": 1000.0}
        )
        assert len(engine.candles) == 1
        assert engine.prices[-1] == 105
        # New timestamp — should append
        engine.ingest_candle(
            {
                "open": 105,
                "high": 106,
                "low": 104,
                "close": 105.5,
                "volume": 60,
                "timestamp": 1300.0,
            }
        )
        assert len(engine.candles) == 2

    def test_bb_width_series_length(self):
        """bb_width_series returns one value per price from period onward."""
        prices = make_ranging(100)
        series = Indicators.bb_width_series(prices, period=20)
        assert len(series) == len(prices) - 20 + 1  # inclusive window
        assert Indicators.bb_width_series(prices[:19], period=20) == []

    def test_buy_updates_position(self):
        # hold_through default ON blocks MR/RANGING buys — base-path test
        engine = HydraEngine(initial_balance=10000, asset="SOL/USDC", hold_through=False)
        # Phase 1: stable ranging to establish Bollinger Bands
        import random

        rng = random.Random(42)
        for i in range(55):
            p = 100.0 + rng.uniform(-0.3, 0.3)
            engine.ingest_candle(
                {
                    "open": p - 0.1,
                    "high": p + 0.2,
                    "low": p - 0.2,
                    "close": p,
                    "volume": 100,
                }
            )
            engine.tick()
        # Phase 2: price dips below BB lower with RSI < 35 to trigger mean reversion BUY
        p = 100.0
        for i in range(20):
            p -= 0.5
            engine.ingest_candle(
                {
                    "open": p + 0.1,
                    "high": p + 0.2,
                    "low": p - 0.2,
                    "close": p,
                    "volume": 100,
                }
            )
            engine.tick()
        # Engine should have opened a position via mean reversion buy
        assert engine.position.size > 0, "Expected position to be open"
        assert engine.position.avg_entry > 0, "Expected valid entry price"
        assert engine.balance < 10000, "Expected balance to decrease after buying"

    def test_candle_memory_bound(self):
        engine = HydraEngine(initial_balance=10000, asset="BTC/USD")
        for i in range(500):
            engine.ingest_candle(
                {
                    "open": 95000,
                    "high": 95100,
                    "low": 94900,
                    "close": 95000,
                    "volume": 100,
                }
            )
        assert len(engine.candles) <= engine.MAX_CANDLES
        assert len(engine.prices) <= engine.MAX_CANDLES

    def test_candle_status(self):
        """Candle status reports forming/closed based on age.

        An older frame must not replace the latest bar. A book whose only
        bar is already old is closed.
        """
        import time as _time

        engine = HydraEngine(initial_balance=10000, asset="SOL/USDC", candle_interval=5)
        engine.ingest_candle(
            {
                "open": 100,
                "high": 101,
                "low": 99,
                "close": 100,
                "volume": 50,
                "timestamp": _time.time(),
            }
        )
        assert engine._candle_status() == "forming"
        engine.ingest_candle(
            {
                "open": 50,
                "high": 51,
                "low": 49,
                "close": 50,
                "volume": 50,
                "timestamp": _time.time() - 600,
            }
        )
        assert engine.prices[-1] == 100
        assert engine._candle_status() == "forming"
        older = HydraEngine(initial_balance=10000, asset="SOL/USDC", candle_interval=5)
        older.ingest_candle(
            {
                "open": 100,
                "high": 101,
                "low": 99,
                "close": 100,
                "volume": 50,
                "timestamp": _time.time() - 600,
            }
        )
        assert older._candle_status() == "closed"

    def test_performance_report(self):
        engine = HydraEngine(initial_balance=10000, asset="BTC/USD")
        for i in range(60):
            engine.ingest_candle(
                {
                    "open": 95000,
                    "high": 95100,
                    "low": 94900,
                    "close": 95000,
                    "volume": 100,
                }
            )
            engine.tick()
        report = engine.get_performance_report()
        assert "HYDRA PERFORMANCE REPORT" in report
        assert "BTC/USD" in report
        assert "Net P&L" in report


class TestSnapshotAndRollback:
    """Tests for snapshot_position/restore_position and win/loss counting."""

    def _make_engine_with_data(self, balance=10000, asset="SOL/USDC"):
        """Create engine with enough candle data for trading."""
        engine = HydraEngine(initial_balance=balance, asset=asset)
        import random

        rng = random.Random(99)
        for i in range(55):
            p = 100.0 + rng.uniform(-0.3, 0.3)
            engine.ingest_candle(
                {
                    "open": p - 0.1,
                    "high": p + 0.2,
                    "low": p - 0.2,
                    "close": p,
                    "volume": 100,
                    "timestamp": float(i),
                }
            )
        return engine

    def test_snapshot_position_roundtrip(self):
        """snapshot_position + restore_position preserves all trade-relevant state."""
        engine = self._make_engine_with_data()
        engine.position.size = 5.0
        engine.position.avg_entry = 95.0
        engine.position.realized_pnl = 1.23
        engine.position.params_at_entry = {"volatile_atr_mult": 2.0}
        engine.balance = 9500.0
        engine.total_trades = 7
        engine.win_count = 3
        engine.loss_count = 4
        engine.trades.append("dummy")

        snap = engine.snapshot_position()

        # Mutate everything
        engine.position.size = 0.0
        engine.position.avg_entry = 0.0
        engine.position.realized_pnl = 0.0
        engine.position.params_at_entry = None
        engine.balance = 0.0
        engine.total_trades = 0
        engine.win_count = 0
        engine.loss_count = 0
        engine.trades.append("extra")

        engine.restore_position(snap)

        assert engine.position.size == 5.0
        assert engine.position.avg_entry == 95.0
        assert engine.position.realized_pnl == 1.23
        assert engine.position.params_at_entry == {"volatile_atr_mult": 2.0}
        assert engine.balance == 9500.0
        assert engine.total_trades == 7
        assert engine.win_count == 3
        assert engine.loss_count == 4
        assert len(engine.trades) == 1  # trimmed back to snapshot length

    def test_winning_round_trip_counted_correctly(self):
        """Full round trip (BUY → SELL close) with profit counts as WIN."""
        engine = HydraEngine(initial_balance=10000, asset="SOL/USDC")
        for i in range(60):
            engine.ingest_candle(
                {
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.0,
                    "volume": 100,
                    "timestamp": float(i),
                }
            )
        # Simulate a profitable trade
        engine.position.size = 1.0
        engine.position.avg_entry = 90.0
        engine.position.params_at_entry = engine.snapshot_params()
        engine.balance = 9910.0
        # Full close (conf > 0.7)
        trade = engine.execute_signal("SELL", 0.75, "close winner", "MOMENTUM")
        assert trade is not None
        assert engine.position.size == 0.0
        assert engine.win_count == 1
        assert engine.loss_count == 0

    def test_losing_round_trip_counted_correctly(self):
        """Full close with loss counts as LOSS."""
        engine = HydraEngine(initial_balance=10000, asset="SOL/USDC")
        for i in range(60):
            engine.ingest_candle(
                {
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.0,
                    "volume": 100,
                    "timestamp": float(i),
                }
            )
        engine.position.size = 1.0
        engine.position.avg_entry = 110.0  # entry above current price = loss
        engine.position.params_at_entry = engine.snapshot_params()
        engine.balance = 9890.0
        trade = engine.execute_signal("SELL", 0.75, "close loser", "MOMENTUM")
        assert trade is not None
        assert engine.position.size == 0.0
        assert engine.win_count == 0
        assert engine.loss_count == 1

    def test_rollback_restores_after_failed_buy(self):
        """Simulates engine commit + rollback for a failed BUY order."""
        # hold_through default ON would re-apply rails on execute_signal
        engine = HydraEngine(initial_balance=10000, asset="SOL/USDC", hold_through=False)
        for i in range(60):
            engine.ingest_candle(
                {
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.0,
                    "volume": 100,
                    "timestamp": float(i),
                }
            )

        # Snapshot before trade
        snap = engine.snapshot_position()
        orig_balance = engine.balance
        orig_pos = engine.position.size
        orig_trades = engine.total_trades

        # Execute a BUY (engine commits internally)
        trade = engine.execute_signal("BUY", 0.70, "test buy", "MOMENTUM")
        assert trade is not None, "Expected BUY trade to be generated"
        assert engine.position.size > orig_pos
        assert engine.balance < orig_balance
        # total_trades only increments on round-trip close, not BUY
        assert engine.total_trades == orig_trades

        # Simulate Kraken failure → rollback
        engine.restore_position(snap)
        assert engine.balance == orig_balance
        assert engine.position.size == orig_pos
        assert engine.total_trades == orig_trades

    def test_rollback_restores_after_failed_sell(self):
        """Simulates engine commit + rollback for a failed SELL order."""
        engine = HydraEngine(initial_balance=10000, asset="SOL/USDC")
        for i in range(60):
            engine.ingest_candle(
                {
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.0,
                    "volume": 100,
                    "timestamp": float(i),
                }
            )
        engine.position.size = 5.0
        engine.position.avg_entry = 95.0
        engine.position.params_at_entry = engine.snapshot_params()
        engine.balance = 9525.0

        snap = engine.snapshot_position()

        # Execute a full SELL (conf > 0.7 → 100%)
        trade = engine.execute_signal("SELL", 0.75, "test sell", "MOMENTUM")
        assert trade is not None, "Expected SELL trade to be generated"
        assert engine.position.size == 0.0
        assert engine.win_count == 1  # profitable trade

        # Simulate failure → rollback
        engine.restore_position(snap)
        assert engine.position.size == 5.0
        assert engine.position.avg_entry == 95.0
        assert engine.win_count == 0
        assert engine.balance == 9525.0


# ═══════════════════════════════════════════════════════════════
# 6. BRAIN TESTS (no API key needed — tests fallback behavior)
# ═══════════════════════════════════════════════════════════════


def _brain_available():
    """Check if brain dependencies (anthropic or openai SDK) are installed."""
    try:
        from hydra_brain import HAS_ANTHROPIC, HAS_OPENAI

        return HAS_ANTHROPIC or HAS_OPENAI
    except ImportError:
        return False


class TestBrain:
    def _skip_if_no_sdk(self):
        """Skip brain tests that require an SDK to construct a HydraBrain."""
        if not _brain_available():
            raise SkipTest("anthropic/openai SDK not installed")

    def _make_state(self, action="BUY", confidence=0.7):
        """Build a minimal engine state dict for brain testing."""
        return {
            "tick": 1,
            "timestamp": 0,
            "asset": "SOL/USDC",
            "price": 100.0,
            "regime": "TREND_UP",
            "strategy": "MOMENTUM",
            "signal": {"action": action, "confidence": confidence, "reason": "Test signal"},
            "position": {"size": 0, "avg_entry": 0, "unrealized_pnl": 0},
            "portfolio": {
                "balance": 1000,
                "equity": 1000,
                "pnl_pct": 0,
                "max_drawdown_pct": 0,
                "peak_equity": 1000,
            },
            "performance": {
                "total_trades": 5,
                "win_count": 3,
                "loss_count": 2,
                "win_rate_pct": 60,
                "sharpe_estimate": 1.5,
            },
            "indicators": {
                "rsi": 55,
                "macd_line": 0.3,
                "macd_signal": -0.2,
                "macd_histogram": 0.5,
                "bb_upper": 105,
                "bb_middle": 100,
                "bb_lower": 95,
                "bb_width": 0.1,
            },
            "trend": {"ema20": 101.0, "ema50": 99.5},
            "volatility": {"atr": 2.5, "atr_pct": 2.5},
            "volume": {"current": 150.0, "avg_20": 120.0},
            "candle_interval": 5,
            "candle_status": "closed",
            "candles": [{"o": 99, "h": 101, "l": 98, "c": 100, "t": i} for i in range(10)],
        }

    def test_fallback_preserves_hold(self):
        self._skip_if_no_sdk()
        from hydra_brain import HydraBrain

        brain = HydraBrain(anthropic_key="sk-ant-test-fake-key")
        state = self._make_state("HOLD", 0.3)
        brain.api_available = False
        decision = brain.deliberate(state)
        assert decision.final_signal == "HOLD"
        assert decision.fallback is True

    def test_budget_guard(self):
        self._skip_if_no_sdk()
        from hydra_brain import HydraBrain

        brain = HydraBrain(anthropic_key="sk-ant-test-fake-key", max_daily_cost=0.0)
        state = self._make_state("BUY", 0.8)
        decision = brain.deliberate(state)
        assert decision.fallback is True  # budget exceeded immediately

    def test_get_stats(self):
        self._skip_if_no_sdk()
        from hydra_brain import HydraBrain

        brain = HydraBrain(anthropic_key="sk-ant-test-fake-key")
        stats = brain.get_stats()
        assert "active" in stats
        assert "decisions_today" in stats
        assert "cost_today" in stats
        assert "model" in stats
        assert stats["decisions_today"] == 0

    def test_json_parser(self):
        self._skip_if_no_sdk()
        from hydra_brain import HydraBrain

        brain = HydraBrain(anthropic_key="sk-ant-test-fake-key")
        # Direct JSON
        assert brain._parse_json('{"a": 1}') == {"a": 1}
        # Wrapped in markdown
        assert brain._parse_json('```json\n{"a": 1}\n```') == {"a": 1}
        # Invalid
        assert brain._parse_json("not json") is None
        # Empty
        assert brain._parse_json("") is None

    def test_json_parser_prose_wrapped_nested(self):
        """Prose-wrapped NESTED JSON must return
        the outermost object, not the first brace-free sub-object (the old
        fallback returned {"p_up": ...} and dropped force_hold/decision)."""
        self._skip_if_no_sdk()
        from hydra_brain import HydraBrain

        brain = HydraBrain(anthropic_key="sk-ant-test-fake-key")
        text = (
            "Here is my analysis:\n"
            '{"thesis": "up", "scenario": {"p_up": 0.6, "p_down": 0.4}, '
            '"force_hold": true}\nHope that helps.'
        )
        out = brain._parse_json(text)
        assert out is not None
        assert out.get("force_hold") is True, out
        assert "scenario" in out and "thesis" in out
        # Braces inside strings must not break balance tracking
        out2 = brain._parse_json('note {"reason": "range {20-45} rsi", "decision": "CONFIRM"} end')
        assert out2 is not None and out2["decision"] == "CONFIRM"
        # Invalid first object, valid second — parser recovers
        assert brain._parse_json('{broken} then {"ok": 1}') == {"ok": 1}

    def test_decision_history_per_pair(self):
        """Decision history is keyed per pair, not a shared flat list."""
        self._skip_if_no_sdk()
        from hydra_brain import HydraBrain

        brain = HydraBrain(anthropic_key="sk-ant-test-fake-key")
        # decision_history should be a dict (per-pair), not a list
        assert isinstance(brain.decision_history, dict)
        # Simulate recording decisions for different pairs
        brain.decision_history["SOL/USDC"] = [
            {
                "tick": 1,
                "action": "CONFIRM",
                "signal": "BUY",
                "conviction": 0.7,
                "escalated": False,
            },
        ]
        brain.decision_history["BTC/USDC"] = [
            {
                "tick": 1,
                "action": "OVERRIDE",
                "signal": "HOLD",
                "conviction": 0.3,
                "escalated": True,
            },
        ]
        # Verify per-pair isolation
        assert len(brain.decision_history["SOL/USDC"]) == 1
        assert len(brain.decision_history["BTC/USDC"]) == 1
        assert brain.decision_history["SOL/USDC"][0]["signal"] == "BUY"
        assert brain.decision_history["BTC/USDC"][0]["signal"] == "HOLD"
        # Verify analyst prompt reads only the current pair's history
        state = self._make_state()
        state["asset"] = "SOL/USDC"
        prompt = brain._build_analyst_prompt(state)
        assert "CONFIRM BUY" in prompt
        assert "OVERRIDE HOLD" not in prompt  # BTC/USDC history should not leak


# ═══════════════════════════════════════════════════════════════
# v2.11.0 — informational-only (tradable=False) engine guard
# ═══════════════════════════════════════════════════════════════


class TestTradableFlag:
    """Verifies HydraEngine's `tradable` gate (v2.11.0).

    When `tradable=False`, _maybe_execute and execute_signal must
    short-circuit to None; the drawdown-based circuit breaker must not
    fire; and snapshot/restore must preserve the flag with a backward-
    compatible default of True on pre-2.11.0 snapshots.
    """

    def _seeded_engine(self, tradable: bool = True) -> HydraEngine:
        eng = HydraEngine(initial_balance=1.0, asset="SOL/BTC", tradable=tradable)
        # Enough candles to clear warmup + enable sizer logic.
        for i in range(60):
            price = 0.0011 + i * 0.000001
            eng.ingest_candle(
                {
                    "open": price,
                    "high": price,
                    "low": price,
                    "close": price,
                    "volume": 100.0,
                    "timestamp": float(1700000000 + i * 300),
                }
            )
        return eng

    def test_execute_signal_buy_returns_none_when_not_tradable(self):
        eng = self._seeded_engine(tradable=False)
        result = eng.execute_signal("BUY", 0.80, "test")
        assert result is None
        # And no state mutation.
        assert eng.position.size == 0.0
        assert eng.balance == 1.0

    def test_execute_signal_sell_flattens_when_not_tradable(self):
        """PR-A: tradable=False blocks entries only. SELL must flatten."""
        eng = HydraEngine(
            initial_balance=1.0,
            asset="SOL/BTC",
            tradable=False,
            hold_through=False,
        )
        for i in range(60):
            price = 0.0011 + i * 0.000001
            eng.ingest_candle(
                {
                    "open": price,
                    "high": price,
                    "low": price,
                    "close": price,
                    "volume": 100.0,
                    "timestamp": float(1700000000 + i * 300),
                }
            )
        eng.position.size = 0.5
        eng.position.avg_entry = 0.001
        result = eng.execute_signal("SELL", 0.85, "test")
        assert result is not None
        assert eng.position.size == 0.0

    def test_build_state_includes_tradable_flag_for_coordinator(self):
        from hydra_engine import CrossPairCoordinator

        eng_t = self._seeded_engine(tradable=True)
        assert eng_t.tick(generate_only=True)["tradable"] is True
        eng_f = self._seeded_engine(tradable=False)
        assert eng_f.tick(generate_only=True)["tradable"] is False

        pairs = ["SOL/USD", "SOL/BTC", "BTC/USD"]
        coord = CrossPairCoordinator(pairs)
        engines = {
            "SOL/USD": HydraEngine(100.0, "SOL/USD", tradable=True, hold_through=False),
            "SOL/BTC": HydraEngine(1.0, "SOL/BTC", tradable=False, hold_through=False),
            "BTC/USD": HydraEngine(100.0, "BTC/USD", tradable=True, hold_through=False),
        }
        states = {}
        for pair, e in engines.items():
            px = 0.002 if pair == "SOL/BTC" else 100.0
            for i in range(55):
                p = px * (1.0 + 0.002 * ((i % 7) - 3))
                e.ingest_candle(
                    {
                        "open": p,
                        "high": p * 1.01,
                        "low": p * 0.99,
                        "close": p,
                        "volume": 50.0,
                        "timestamp": float(1_700_000_000 + i * 300),
                    }
                )
            states[pair] = e.tick(generate_only=True)
        states["BTC/USD"]["regime"] = "RANGING"
        states["SOL/USD"]["regime"] = "TREND_DOWN"
        states["SOL/USD"]["position"] = {"size": 1.0, "avg_entry": 100.0, "unrealized_pnl": 0.0}
        states["SOL/BTC"]["regime"] = "TREND_UP"
        assert states["SOL/BTC"]["tradable"] is False
        ov = coord.get_overrides(states)
        sol = ov.get("SOL/USD")
        assert sol is None or "swap" not in (sol or {}), (
            f"Rule3 must not swap into untradable bridge; got {sol}"
        )

    def test_missing_tradable_key_defaults_true(self):
        # Pre-2.11.0 snapshot: no `tradable` key. Engine must come back
        # with tradable=True so existing resume flows are unaffected.
        eng = HydraEngine(initial_balance=100.0, asset="SOL/USDC", tradable=False)
        legacy_snap = {
            "balance": 100.0,
            "position_size": 0.0,
            "position_avg_entry": 0.0,
            "position_realized_pnl": 0.0,
            "position_params_at_entry": None,
            "total_trades": 0,
            "win_count": 0,
            "loss_count": 0,
            "trades_len": 0,
            "equity_history_len": 0,
            "peak_equity": 100.0,
            "max_drawdown": 0.0,
            "gross_profit": 0.0,
            "gross_loss": 0.0,
            # no "tradable" key
        }
        eng.restore_position(legacy_snap)
        assert eng.tradable is True


# ═══════════════════════════════════════════════════════════════
# TEST: HF-004 — snapshot_runtime/restore_runtime round-trip for trades
# ═══════════════════════════════════════════════════════════════


class TestSnapshotTradesRoundTrip:
    """Regression tests for HF-004 (trades list lost on --resume).

    Before the fix, snapshot_runtime omitted self.trades, so restore_runtime
    started every resumed session with an empty trades list even though
    total_trades/win_count/loss_count were restored correctly. This broke
    per-pair P&L calculations that iterate over engine.trades.
    """

    def test_restore_runtime_skips_non_dict_entries(self):
        """restore_runtime must silently skip non-dict entries (string, None, list).
        Valid dicts with missing optional fields get defaults."""
        from hydra_engine import HydraEngine

        eng = HydraEngine(initial_balance=100.0, asset="SOL/USDC")
        snap = {
            "trades": [
                {
                    "action": "BUY",
                    "asset": "SOL/USDC",
                    "price": 100.0,
                    "amount": 0.5,
                    "value": 50.0,
                    "reason": "ok",
                    "confidence": 0.75,
                    "strategy": "MOMENTUM",
                    "timestamp": 1700000000.0,
                },
                "not-a-dict",  # skipped
                None,  # skipped
                ["not", "a", "dict"],  # skipped
                {
                    "action": "BUY",
                    "asset": "SOL/USDC",
                    "price": 110.0,
                    "amount": 0.3,
                    "value": 33.0,
                    "reason": "ok2",
                    "confidence": 0.65,
                    "strategy": "MOMENTUM",
                    "timestamp": 1700000300.0,
                },
            ],
        }
        eng.restore_runtime(snap)
        assert len(eng.trades) == 2, (
            f"expected 2 good trades after skipping non-dicts, got {len(eng.trades)}"
        )

    def test_restore_runtime_handles_unparseable_numeric_fields(self):
        """A dict whose 'price' isn't a number should be skipped via the
        try/except in the restore loop, not crash the whole restore."""
        from hydra_engine import HydraEngine

        eng = HydraEngine(initial_balance=100.0, asset="SOL/USDC")
        snap = {
            "trades": [
                {
                    "action": "BUY",
                    "asset": "SOL/USDC",
                    "price": "not-a-number",
                    "amount": 0.5,
                    "value": 50.0,
                    "reason": "bad",
                    "confidence": 0.75,
                    "strategy": "MOMENTUM",
                    "timestamp": 1700000000.0,
                },
                {
                    "action": "BUY",
                    "asset": "SOL/USDC",
                    "price": 100.0,
                    "amount": 0.5,
                    "value": 50.0,
                    "reason": "ok",
                    "confidence": 0.75,
                    "strategy": "MOMENTUM",
                    "timestamp": 1700000000.0,
                },
            ],
        }
        eng.restore_runtime(snap)
        assert len(eng.trades) == 1, (
            f"expected 1 good trade after skipping unparseable, got {len(eng.trades)}"
        )


# ═══════════════════════════════════════════════════════════════
# RUNNER
# ═══════════════════════════════════════════════════════════════

# ── engine audit fixes ──
# Engine fixes from the 2026-10 audit, each pinned by a regression test.


def _feed(eng, closes, t0=1_700_000_000.0, spread=0.004):
    for i, c in enumerate(closes):
        eng.ingest_candle(
            {
                "open": c,
                "high": c * (1 + spread),
                "low": c * (1 - spread),
                "close": c,
                "volume": 10.0,
                "timestamp": t0 + i * 3600,
            }
        )


def test_volatile_dump_still_triggers_the_downtrend_flatten(monkeypatch):
    """A dump spikes ATR/BB width, so detect() says VOLATILE and never
    TREND_DOWN. The hold-through flatten keyed on the label rode the dump."""
    monkeypatch.setenv("HYDRA_TREND_OVERLAY", "0")
    eng = HydraEngine(initial_balance=1000.0, asset="BTC/USD", hold_through=True)
    closes = [100.0 + 0.02 * i for i in range(80)]
    price = closes[-1]
    for _ in range(12):  # -1.5%/h with widening ranges
        price *= 0.985
        closes.append(price)
    for i, c in enumerate(closes):
        wide = 0.004 if i < 80 else 0.03
        eng.ingest_candle(
            {
                "open": c,
                "high": c * (1 + wide),
                "low": c * (1 - wide),
                "close": c,
                "volume": 10.0,
                "timestamp": 1_700_000_000.0 + i * 3600,
            }
        )
    eng.position.size, eng.position.avg_entry = 1.0, 101.0
    regime = RegimeDetector.detect(eng.candles, eng.prices)
    assert regime == Regime.VOLATILE
    assert RegimeDetector.trend_down(eng.prices)
    sig = Signal(SignalAction.HOLD, 0.5, "Grid HOLD", Strategy.GRID)
    out = eng._apply_hold_through(regime, sig)
    assert out.action == SignalAction.SELL
    assert "force_flatten" in out.reason


def test_volatile_without_a_downtrend_does_not_flatten(monkeypatch):
    monkeypatch.setenv("HYDRA_TREND_OVERLAY", "0")
    eng = HydraEngine(initial_balance=1000.0, asset="BTC/USD", hold_through=True)
    _feed(eng, [100.0 + 0.05 * i for i in range(80)])
    eng.position.size, eng.position.avg_entry = 1.0, 100.0
    sig = Signal(SignalAction.HOLD, 0.5, "Grid HOLD", Strategy.GRID)
    out = eng._apply_hold_through(Regime.VOLATILE, sig)
    assert out.action == SignalAction.HOLD


def test_cvd_sigma_does_not_depend_on_where_the_buffer_starts():
    """The slope was normalised by |mean cumulative CVD|, whose zero is the
    oldest bar in the buffer: one candle 250 bars back flipped the sign."""
    random.seed(7)
    rows = []
    for i in range(400):
        c = 100.0 + random.uniform(-1, 1)
        rows.append(
            {
                "open": c,
                "high": c + 0.5,
                "low": c - 0.5,
                "close": c + random.uniform(-0.4, 0.4),
                "volume": random.uniform(50, 150),
                "timestamp": i * 3600.0,
            }
        )

    def sigma(skip, first_volume=None):
        eng = HydraEngine(initial_balance=1000.0, asset="BTC/USD", candle_interval=60)
        for j, r in enumerate(rows[skip:]):
            r = dict(r)
            if j == 0 and first_volume is not None:
                r["volume"] = first_volume
            eng.ingest_candle(r)
        return eng.cvd_divergence_sigma()

    base = sigma(150)
    assert base is not None
    assert sigma(150, first_volume=3000.0) == base
    assert sigma(149) == base


def test_trend_vol_multiplier_caps_a_volatile_market(monkeypatch):
    monkeypatch.delenv("HYDRA_TREND_OVERLAY", raising=False)
    eng = HydraEngine(initial_balance=1000.0, asset="BTC/USD")
    random.seed(3)
    daily = []
    px = 100.0
    for d in range(100):  # vol computable (>22 closes) but score is None (<210)
        px *= math.exp(random.gauss(0, 0.05))
        daily.append({"timestamp": d * 86400.0, "close": px})
    eng.seed_daily_closes(daily)
    assert eng.daily_trend_score() is None
    assert eng.daily_realized_vol_pct() is not None
    assert eng._trend_vol_multiplier() == pytest.approx(30.0 / eng.daily_realized_vol_pct())


def test_remainder_write_off_books_the_closed_pnl():
    """set_base_remainder zeroed the book but kept realized_pnl, so the
    next round trip inherited it (a real -5 trip was booked as a +4 win)."""
    eng = HydraEngine(initial_balance=1000.0, asset="ETH/USD")
    eng.position.size = 0.1
    eng.position.avg_entry = 100.0
    eng.position.realized_pnl = 9.0
    eng.set_base_remainder(0.9, 0.9)  # exchange had 0.9, all of it sold
    assert eng.position.size == 0.0
    assert eng.position.realized_pnl == 0.0
    assert eng.total_trades == 1 and eng.win_count == 1
    assert eng.gross_profit == 9.0


def test_default_on_switches_need_an_explicit_off(monkeypatch):
    from hydra_engine import _env_default_on

    for raw, expected in (
        ("", True),
        ("enabled", True),
        ("1", True),
        ("0", False),
        ("false", False),
        (" OFF ", False),
        ("no", False),
    ):
        monkeypatch.setenv("HYDRA_HOLD_THROUGH", raw)
        assert _env_default_on("HYDRA_HOLD_THROUGH") is expected, raw
        assert HydraEngine(asset="BTC/USD").hold_through is expected, raw
    monkeypatch.delenv("HYDRA_HOLD_THROUGH")
    assert _env_default_on("HYDRA_HOLD_THROUGH") is True


def test_intra_candle_ticks_keep_one_equity_point_per_candle():
    eng = HydraEngine(initial_balance=1000.0, asset="BTC/USD")
    _feed(eng, [100.0 + 0.1 * i for i in range(40)])
    before = len(eng.equity_history)
    for _ in range(12):  # live: 12 ticks on the same forming bar
        eng.tick()
    assert len(eng.equity_history) == before + 1
    eng.ingest_candle(
        {
            "open": 104,
            "high": 104.5,
            "low": 103.5,
            "close": 104,
            "volume": 10.0,
            "timestamp": 1_700_000_000.0 + 40 * 3600,
        }
    )
    eng.tick()
    assert len(eng.equity_history) == before + 2


# ── warmup unified ──
# No blanket 50-bar hold. Indicators publish as soon as a price exists,


_T0 = 1_700_000_000.0


def _flat(n, price=100.0):
    prices = [price] * n
    candles = [Candle(price, price, price, price, 1.0, _T0 + float(i) * 3600.0) for i in range(n)]
    return prices, candles


def test_first_bar_publishes_rsi_instead_of_a_warmup_hold():
    eng = HydraEngine(initial_balance=1000.0, asset="BTC/USD", hold_through=False)
    eng.ingest_candle(
        {
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "volume": 10.0,
            "timestamp": 1_700_000_000.0,
        }
    )
    state = eng.tick(generate_only=True)
    assert state["indicators"]["rsi"] == 50.0
    assert state["indicators"]["price"] == 100.0


def test_collapsed_band_is_not_a_buy():
    prices, candles = _flat(8)
    grid = SignalGenerator.generate(Strategy.GRID, prices, candles)
    mean = SignalGenerator.generate(Strategy.MEAN_REVERSION, prices, candles)
    assert grid.action == SignalAction.HOLD
    assert "not formed" in grid.reason
    assert mean.action == SignalAction.HOLD
    assert "not formed" in mean.reason


def test_mean_reversion_can_fire_before_50_bars():
    """A real Bollinger touch plus a real RSI, on fewer than 50 closes."""
    prices = []
    candles = []
    px = 100.0
    for i in range(24):
        px = 100.0 + (0.3 if i % 2 else -0.3)
        prices.append(px)
        candles.append(Candle(px, px + 0.2, px - 0.2, px, 10.0, _T0 + float(i) * 3600.0))
    for i, px in enumerate((99.2, 98.4, 97.6, 96.8, 96.0, 95.2), start=24):
        prices.append(px)
        candles.append(Candle(px + 0.2, px + 0.2, px - 0.3, px, 20.0, _T0 + float(i) * 3600.0))
    assert len(prices) < 50
    sig = SignalGenerator.generate(Strategy.MEAN_REVERSION, prices, candles)
    assert sig.action == SignalAction.BUY
    assert sig.indicators["rsi"] < 35

    eng = HydraEngine(initial_balance=10_000.0, asset="BTC/USD", hold_through=False)
    for c in candles:
        eng.ingest_candle(
            {
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
                "timestamp": c.timestamp,
            }
        )
    state = eng.tick(generate_only=True)
    assert state["signal"]["action"] == "BUY"
    assert len(eng.prices) < 50


# ── kelly edge ──
# PR-D: excess-over-threshold Kelly + timeframe friction.


def test_conf_at_min_sizes_less_than_old_formula():
    s = PositionSizer(**SIZING_COMPETITION)
    # Old edge at 0.65 was 0.30 → half-Kelly 0.15 of bankroll
    # New edge at 0.65 is 0.10 → half-Kelly 0.05 of bankroll
    size = s.calculate(0.65, 100.0, 50.0, "SOL/USD")
    notional = size * 50.0
    assert notional == pytest.approx(5.0, rel=1e-6)  # 5% of balance
    assert notional < 15.0  # old was 15%


def test_conf_one_reaches_half_kelly_cap():
    s = PositionSizer(**SIZING_COMPETITION)
    size = s.calculate(1.0, 100.0, 50.0, "SOL/USD")
    notional = size * 50.0
    # edge 1.0 * 0.50 = 0.50, but max_position 0.40 clamps
    assert notional == pytest.approx(40.0, rel=1e-6)


def test_friction_hurdle_higher_on_1h(monkeypatch):
    monkeypatch.delenv("HYDRA_FRICTION_GATE_DISABLED", raising=False)
    eng = HydraEngine(initial_balance=100.0, asset="SOL/USD", candle_interval=60)
    # Seed with tiny expected move MR signal via direct _maybe_execute path
    for i in range(40):
        p = 100.0 + 0.01 * i
        eng.ingest_candle(
            {
                "open": p,
                "high": p + 0.05,
                "low": p - 0.05,
                "close": p,
                "volume": 10,
                "timestamp": float(i),
            }
        )
    # Force a BUY with tiny BB distance by using MOMENTUM with low atr
    sig = Signal(
        action=SignalAction.BUY,
        confidence=0.90,
        reason="t",
        strategy=Strategy.MOMENTUM,
        indicators={"atr_pct": 0.3, "price": eng.prices[-1]},
    )
    # 2*0.3 = 0.6% < 2.0% 1h hurdle
    before = eng.friction_skips
    t = eng._maybe_execute(sig)
    assert t is None
    assert eng.friction_skips == before + 1


# ── ai cost size ──
# BUY size tracks whether expected profit covers the decision's API cost.


ROOT = pathlib.Path(__file__).resolve().parent.parent


def _engine():
    e = HydraEngine(initial_balance=1_000.0, asset="SOL/USD", hold_through=False)
    e.prices.append(100.0)
    e.candle_interval = 15
    return e


def _buy():
    return Signal(
        SignalAction.BUY,
        0.80,
        "test",
        Strategy.MOMENTUM,
        indicators={"price": 100.0, "atr_pct": 2.0},
    )


def test_factor_math():
    f = HydraEngine.ai_cost_size_factor
    assert f(None, 5) == 1.0
    assert f(10, 0) == 1.0
    assert f(4, 10) == 0.0
    assert abs(f(10, 2.5) - 0.75) < 1e-9


def test_cost_scales_the_buy_and_a_larger_cost_skips_it():
    os.environ["HYDRA_TREND_CONVICTION_SIZING"] = "0"
    try:
        full = _engine()._maybe_execute(_buy())
        assert full is not None
        # 2 x atr_pct, scored on the order that would actually be sent.
        profit = full.amount * full.price * (4.0 / 100.0)
        half_cost = profit / 2.0
        e = _engine()
        scaled = e._maybe_execute(_buy(), decision_cost_usd=half_cost)
        assert scaled is not None
        assert abs(scaled.amount - full.amount * 0.5) / full.amount < 0.02
        skipped = _engine()._maybe_execute(_buy(), decision_cost_usd=profit + 1.0)
        assert skipped is None
    finally:
        os.environ.pop("HYDRA_TREND_CONVICTION_SIZING", None)


def test_sell_ignores_decision_cost():
    e = _engine()
    e.position.size = 1.0
    e.position.avg_entry = 90.0
    trade = e._maybe_execute(
        Signal(
            SignalAction.SELL,
            0.9,
            "exit",
            Strategy.MOMENTUM,
            indicators={"price": 100.0, "atr_pct": 0.1},
        ),
        decision_cost_usd=10_000.0,
    )
    assert trade is not None and trade.action == "SELL"


# ── hold through ──
# Hold-through rails (product default ON).


def _engine_hold_through(hold: bool = True, balance: float = 1000.0) -> HydraEngine:
    return HydraEngine(
        initial_balance=balance,
        asset="SOL/USD",
        hold_through=hold,
        candle_interval=60,
    )


def test_qfe_profit_exit_not_swallowed_by_ride_trend():
    """Agent rewrites the reason to [QFE PROFIT EXIT]; ride-trend must not HOLD it."""
    eng = _engine_hold_through(True)
    eng.position.size = 1.0
    eng.position.avg_entry = 100.0
    sig = Signal(
        SignalAction.SELL,
        0.80,
        "[QFE PROFIT EXIT] profit 1.4% >= 1.0%",
        Strategy.MOMENTUM,
    )
    out = eng._apply_hold_through(Regime.TREND_UP, sig)
    assert out.action == SignalAction.SELL


def test_high_conf_alone_does_not_exit_mid_trend():
    """Calibration: conf is not a useful mid-trend exit gate — ride instead."""
    eng = _engine_hold_through(True)
    eng.position.size = 1.0
    eng.position.avg_entry = 100.0
    sig = Signal(SignalAction.SELL, 0.90, "strong fade", Strategy.MOMENTUM)
    out = eng._apply_hold_through(Regime.TREND_UP, sig)
    assert out.action == SignalAction.HOLD
    assert "ride_trend" in out.reason


def test_force_flatten_trend_down():
    eng = _engine_hold_through(True)
    eng.position.size = 1.0
    eng.position.avg_entry = 100.0
    sig = Signal(SignalAction.HOLD, 0.5, "idle", Strategy.DEFENSIVE)
    out = eng._apply_hold_through(Regime.TREND_DOWN, sig)
    assert out.action == SignalAction.SELL
    assert out.confidence >= eng.HOLD_THROUGH_FLATTEN_CONF
    assert "force_flatten" in out.reason


def test_entry_floor_is_065():
    """Bakeoff: 0.65 entry floor (0.55 re-opened losses)."""
    assert HydraEngine.HOLD_THROUGH_BUY_MIN_CONF == 0.65


# ── params ──
# Saved hourly-engine settings: always inside their bounds, never a crash.


@pytest.mark.parametrize(
    "text, key, expected",
    [
        ('{"params": {"trend_ema_ratio": 1.01}}', "trend_ema_ratio", 1.01),
        ('{"params": {"momentum_rsi_upper": 500}}', "momentum_rsi_upper", 90.0),
        ('{"params": {"min_confidence_threshold": 0.55}}', "min_confidence_threshold", 0.65),
        ('{"params": {"volatile_atr_mult": NaN}}', "volatile_atr_mult", 1.8),
        ('{"params": {"volatile_atr_mult": "x"}}', "volatile_atr_mult", 1.8),
    ],
)
def test_saved_values_are_clamped_or_ignored(tmp_path, text, key, expected):
    path = tmp_path / "hydra_params_BTC_USD.json"
    path.write_text(text)
    assert params_path("BTC/USD", str(tmp_path)) == str(path)
    assert load_params("BTC/USD", str(tmp_path)) == {**DEFAULT_PARAMS, key: expected}
    reset_params("BTC/USD", str(tmp_path))
    reset_params("BTC/USD", str(tmp_path))
    assert load_params("BTC/USD", str(tmp_path)) == DEFAULT_PARAMS


@pytest.mark.parametrize("text", ["{", "[]", '{"params": 3}', "{}"])
def test_an_unreadable_file_is_set_aside_not_lost(tmp_path, text):
    path = tmp_path / "hydra_params_BTC_USD.json"
    path.write_text(text)
    assert load_params("BTC/USD", str(tmp_path)) == DEFAULT_PARAMS
    assert not path.exists()
    assert [p.read_text() for p in tmp_path.glob("*.rejected.*")] == [text]


def test_the_engine_clamps_settings_and_refuses_an_inverted_band():
    e = HydraEngine(1000.0, "BTC/USD")
    e.apply_tuned_params({k: 1e9 for k in PARAM_BOUNDS} | {"nonsense": 1, "trend_ema_ratio": None})
    assert e.volatile_atr_mult == 3.0 and e.volatile_bb_mult == 3.0
    assert e.trend_ema_ratio == DEFAULT_PARAMS["trend_ema_ratio"]
    assert (e.momentum_rsi_lower, e.momentum_rsi_upper) == (45.0, 90.0)
    assert e.sizer.min_confidence == 0.80
    json.dumps(e.snapshot_params())
