"""Coordination."""

from __future__ import annotations

import math

from hydra_agent import HydraAgent
from hydra_engine import CrossPairCoordinator, HydraEngine, OrderBookAnalyzer

# ── cross pair ──
# HYDRA Cross-Pair Coordinator Test Suite


# ═══════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════

PAIRS = ["SOL/USDC", "SOL/BTC", "BTC/USDC"]


def make_state(regime, signal_action="HOLD", confidence=0.5, position_size=0.0, price=100.0):
    """Build a minimal engine state dict for testing."""
    return {
        "regime": regime,
        "signal": {"action": signal_action, "confidence": confidence, "reason": "test"},
        "position": {"size": position_size, "avg_entry": price, "unrealized_pnl": 0.0},
        "price": price,
        "portfolio": {"balance": 100.0, "equity": 100.0, "pnl_pct": 0.0},
    }


# ═══════════════════════════════════════════════════════════════
# 1. INITIALIZATION TESTS
# ═══════════════════════════════════════════════════════════════


class TestInit:
    def test_get_overrides_empty_pairs_is_noop(self):
        """Pathological: empty pair list. Triangle None, overrides empty."""
        coord = CrossPairCoordinator([])
        assert coord.triangle is None
        assert coord.get_overrides({}) == {}


# ═══════════════════════════════════════════════════════════════
# 2. REGIME HISTORY TRACKING
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# 3. RULE 1: BTC LEADS SOL DOWN
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# 4. RULE 2: BTC RECOVERY BOOST
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# 5. RULE 3: COORDINATED SWAP
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# 6. NO OVERRIDE BASELINES
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# 7. RULE PRIORITY (Rule 1 vs Rule 3 conflict)
# ═══════════════════════════════════════════════════════════════


class TestRulePriority:
    def test_rule1_fires_when_sol_up_and_btc_down(self):
        """Rule 1 fires when BTC is down and SOL is still up. Rule 3 cannot fire
        simultaneously because it requires SOL/USDC TREND_DOWN."""
        coord = CrossPairCoordinator(PAIRS)
        states = {
            "BTC/USDC": make_state("TREND_DOWN"),
            "SOL/USDC": make_state("TREND_UP", position_size=5.0),
            "SOL/BTC": make_state("TREND_UP"),
        }
        overrides = coord.get_overrides(states)
        assert "SOL/USDC" in overrides
        assert overrides["SOL/USDC"]["action"] == "OVERRIDE"
        assert overrides["SOL/USDC"]["signal"] == "SELL"
        # Rule 3 requires SOL/USDC TREND_DOWN, so no swap here
        assert "swap" not in overrides["SOL/USDC"]

    def test_rule3_fires_independently_of_rule1(self):
        """Rule 3 fires when SOL/USDC is TREND_DOWN (Rule 1 doesn't apply)."""
        coord = CrossPairCoordinator(PAIRS)
        states = {
            "BTC/USDC": make_state("RANGING"),  # Not TREND_DOWN, so Rule 1 doesn't fire
            "SOL/USDC": make_state("TREND_DOWN", position_size=5.0),
            "SOL/BTC": make_state("TREND_UP"),
        }
        overrides = coord.get_overrides(states)
        assert "SOL/USDC" in overrides
        assert "swap" in overrides["SOL/USDC"]


# ═══════════════════════════════════════════════════════════════
# 7b. RULE 4 — SIGNAL CONFLUENCE (v2.11.0)
# ═══════════════════════════════════════════════════════════════


def _co_move_prices(n=80, drift=0.0005, shared_noise_amp=0.015, rng_seed=11):
    """Two tightly co-moving price series (ρ ≈ 1 across log-returns).
    drift gives both a small upward trend; shared_noise_amp injects the
    SAME random shock on both series so the log-return variance is
    non-zero AND identical, driving ρ to exactly 1.
    """
    import random

    rng = random.Random(rng_seed)
    a = [100.0]
    b = [0.0012]
    for _ in range(n):
        shock = rng.uniform(-1, 1) * shared_noise_amp
        a.append(a[-1] * math.exp(drift + shock))
        b.append(b[-1] * math.exp(drift + shock))
    return a, b


def make_state_with_signal(regime, action="HOLD", confidence=0.5, position_size=0.0, price=100.0):
    """Variant of make_state that lets us set a specific signal action."""
    return {
        "regime": regime,
        "signal": {"action": action, "confidence": confidence, "reason": "test"},
        "position": {"size": position_size, "avg_entry": price, "unrealized_pnl": 0.0},
        "price": price,
        "portfolio": {"balance": 100.0, "equity": 100.0, "pnl_pct": 0.0},
    }


class TestRule4Confluence:
    """Rule 4: SOL/BTC + SOL/USDC same-direction signal confluence."""

    def test_buy_confluence_boosts_when_rho_high(self):
        """Both BUY + high ρ → SOL/USDC gets a bounded confidence boost."""
        coord = CrossPairCoordinator(PAIRS)
        # Same-direction BUY; Rule 3 won't trigger because SOL/USDC is RANGING.
        states = {
            "BTC/USDC": make_state_with_signal("RANGING"),
            "SOL/USDC": make_state_with_signal("RANGING", action="BUY", confidence=0.68),
            "SOL/BTC": make_state_with_signal("RANGING", action="BUY", confidence=0.72),
        }
        prices_usdc, prices_btc = _co_move_prices()
        overrides = coord.get_overrides(
            states,
            price_series={"SOL/USDC": prices_usdc, "SOL/BTC": prices_btc},
        )
        assert "SOL/USDC" in overrides
        ov = overrides["SOL/USDC"]
        assert ov["action"] == "ADJUST"
        assert ov["signal"] == "BUY"
        assert ov["confidence_adj"] > 0.68, "confidence must be boosted above baseline"
        assert ov["confidence_adj"] <= 0.95, "boost must respect the 0.95 ceiling"
        src = ov["confluence_source"]
        assert src["source_pair"] == "SOL/BTC"
        assert src["rho"] > 0.5
        assert 0.0 < src["bonus"] <= 0.10

    def test_sell_confluence_requires_sol_position(self):
        """Sell confluence only fires when we hold SOL via SOL/USDC."""
        coord = CrossPairCoordinator(PAIRS)
        states_no_pos = {
            "BTC/USDC": make_state_with_signal("RANGING"),
            "SOL/USDC": make_state_with_signal(
                "RANGING", action="SELL", confidence=0.70, position_size=0.0
            ),
            "SOL/BTC": make_state_with_signal("RANGING", action="SELL", confidence=0.70),
        }
        prices_usdc, prices_btc = _co_move_prices()
        overrides_no = coord.get_overrides(
            states_no_pos,
            price_series={"SOL/USDC": prices_usdc, "SOL/BTC": prices_btc},
        )
        ov_no = overrides_no.get("SOL/USDC")
        assert ov_no is None or "confluence_source" not in ov_no

        coord2 = CrossPairCoordinator(PAIRS)
        states_pos = dict(states_no_pos)
        states_pos["SOL/USDC"] = make_state_with_signal(
            "RANGING", action="SELL", confidence=0.70, position_size=5.0
        )
        overrides_pos = coord2.get_overrides(
            states_pos,
            price_series={"SOL/USDC": prices_usdc, "SOL/BTC": prices_btc},
        )
        ov_pos = overrides_pos.get("SOL/USDC")
        assert ov_pos is not None
        assert ov_pos.get("confluence_source") is not None
        assert ov_pos["signal"] == "SELL"


# ═══════════════════════════════════════════════════════════════
# 8. SHARPE ANNUALIZATION FIX
# ═══════════════════════════════════════════════════════════════


class TestSharpeAnnualization:
    def test_5min_candle_different_from_1min(self):
        """Sharpe should differ based on candle interval."""
        engine_1m = HydraEngine(initial_balance=10000, asset="BTC/USD", candle_interval=1)
        engine_5m = HydraEngine(initial_balance=10000, asset="BTC/USD", candle_interval=5)

        # Feed identical equity history
        equity = [10000 + i * 10 for i in range(60)]
        engine_1m.equity_history = list(equity)
        engine_5m.equity_history = list(equity)

        sharpe_1m = engine_1m._calc_sharpe()
        sharpe_5m = engine_5m._calc_sharpe()

        # 1-min should have higher annualized Sharpe (more periods per year)
        assert sharpe_1m > sharpe_5m
        assert sharpe_5m > 0


# ═══════════════════════════════════════════════════════════════
# TEST RUNNER
# ═══════════════════════════════════════════════════════════════

# ── bridge policy ──
# Bridge (SOL/BTC) signal-only default + engine exit_only drain mode.


def _uptrend_engine(**kw) -> HydraEngine:
    eng = HydraEngine(initial_balance=10000.0, asset="SOL/BTC", **kw)
    px = 0.0012
    for i in range(60):
        px *= 1.004
        eng.ingest_candle(
            {
                "open": px * 0.999,
                "high": px * 1.002,
                "low": px * 0.997,
                "close": px,
                "volume": 100.0,
                "timestamp": 1700000000 + i * 3600,
            }
        )
    return eng


# ─── engine exit_only mechanics ────────────────────────────────


def test_exit_only_refuses_buy():
    eng = _uptrend_engine(hold_through=False)
    eng.exit_only = True
    trade = eng.execute_signal("BUY", 0.9, "entry attempt", "MOMENTUM")
    assert trade is None


def test_exit_only_allows_sell():
    eng = _uptrend_engine(hold_through=False)
    eng.exit_only = True
    eng.position.size = 1.0
    eng.position.avg_entry = 0.001
    trade = eng.execute_signal("SELL", 0.9, "drain", "DEFENSIVE")
    assert trade is not None and trade.action == "SELL"
    assert eng.position.size == 0.0


def test_exit_only_default_off():
    eng = HydraEngine(initial_balance=100.0, asset="SOL/USD")
    assert eng.exit_only is False


def test_exit_only_does_not_block_hold_through_flatten():
    """Drain mode + hold-through force-flatten must compose: the flatten
    SELL flows through exit_only untouched."""
    eng = _uptrend_engine(hold_through=True)
    eng.exit_only = True
    eng.position.size = 1.0
    eng.position.avg_entry = 0.001
    # Downtrend history so rails force-flatten
    px = eng.prices[-1]
    for i in range(60):
        px *= 0.994
        eng.ingest_candle(
            {
                "open": px * 1.001,
                "high": px * 1.003,
                "low": px * 0.997,
                "close": px,
                "volume": 100.0,
                "timestamp": 1700300000 + i * 3600,
            }
        )
    state = eng.tick()
    assert eng.position.size == 0.0, state["signal"]


# ─── agent bridge policy ───────────────────────────────────────


def _agent_with_bridge(paper: bool, position: float = 0.0):
    agent = object.__new__(HydraAgent)
    agent.paper = paper
    eng = _uptrend_engine()
    eng.position.size = position
    eng.position.avg_entry = 0.001 if position else 0.0
    agent.engines = {"SOL/BTC": eng}
    agent.pairs = ["SOL/BTC"]
    return agent, eng


def test_bridge_seeds_signal_only_by_default(monkeypatch):
    monkeypatch.delenv("HYDRA_BRIDGE_TRADING", raising=False)
    agent, eng = _agent_with_bridge(paper=False)
    agent._set_engine_balances(100.0)
    assert eng.exit_only is True
    assert eng.tradable is False
    assert eng.balance == 0.0


def test_bridge_with_position_drains_not_strands(monkeypatch):
    """A held bridge position must remain sellable (tradable + exit_only),
    never frozen by the signal-only default. In TREND_UP the ride rail may
    defer the exit (riding a winner is intended even while draining), so
    drive the drain from a RANGING regime where rails pass SELLs through."""
    monkeypatch.delenv("HYDRA_BRIDGE_TRADING", raising=False)
    agent = object.__new__(HydraAgent)
    agent.paper = False
    # Pure ranging tape from scratch so hold-through does not ride the exit.
    eng = HydraEngine(initial_balance=10000.0, asset="SOL/BTC")
    px = 0.0012
    for i in range(80):
        close = px * (1.0 + (0.002 if i % 2 else -0.002))
        eng.ingest_candle(
            {
                "open": px,
                "high": px * 1.003,
                "low": px * 0.997,
                "close": close,
                "volume": 100.0,
                "timestamp": 1700300000 + i * 3600,
            }
        )
    eng.position.size = 0.5
    eng.position.avg_entry = 0.001
    agent.engines = {"SOL/BTC": eng}
    agent.pairs = ["SOL/BTC"]
    agent._set_engine_balances(100.0)
    assert eng.exit_only is True
    assert eng.tradable is True  # exit path open
    trade = eng.execute_signal("SELL", 0.9, "drain", "DEFENSIVE")
    assert trade is not None and eng.position.size == 0.0
    # And no new entry can open
    assert eng.execute_signal("BUY", 0.9, "re-entry", "MOMENTUM") is None


def test_bridge_optin_restores_trading(monkeypatch):
    monkeypatch.setenv("HYDRA_BRIDGE_TRADING", "1")
    agent, eng = _agent_with_bridge(paper=True)
    agent._get_asset_prices = lambda: {"BTC": 80000.0}
    agent._set_engine_balances(100.0)
    assert eng.exit_only is False
    assert eng.tradable is True


def test_refresh_deactivates_flat_bridge(monkeypatch):
    monkeypatch.delenv("HYDRA_BRIDGE_TRADING", raising=False)
    agent, eng = _agent_with_bridge(paper=False, position=0.5)
    agent._set_engine_balances(100.0)
    assert eng.tradable is True
    eng.position.size = 0.0  # drained
    agent._refresh_tradable_flags()
    assert eng.tradable is False
    assert eng.exit_only is True


def test_refresh_never_reactivates_bridge_on_btc_balance(monkeypatch):
    """BTC landing in the account must not re-arm bridge entries."""
    monkeypatch.delenv("HYDRA_BRIDGE_TRADING", raising=False)
    agent, eng = _agent_with_bridge(paper=False)
    agent._set_engine_balances(100.0)
    agent._get_real_quote_balance = lambda q: 1.0  # plenty of BTC
    agent._refresh_tradable_flags()
    assert eng.tradable is False
    assert eng.exit_only is True


# ── order book ──
# HYDRA Order Book Analyzer Test Suite


# ═══════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════


def make_depth(bid_prices, bid_volumes, ask_prices, ask_volumes, nested=False):
    """Build a synthetic Kraken depth dict.

    Args:
        bid_prices: list of bid prices (descending)
        bid_volumes: list of bid volumes
        ask_prices: list of ask prices (ascending)
        ask_volumes: list of ask volumes
        nested: if True, wrap in Kraken's {"PAIR": {...}} format
    """
    bids = [[str(p), str(v), 1000000] for p, v in zip(bid_prices, bid_volumes)]
    asks = [[str(p), str(v), 1000000] for p, v in zip(ask_prices, ask_volumes)]
    data = {"bids": bids, "asks": asks}
    if nested:
        return {"BTCUSDC": data}
    return data


def bullish_depth(price=100.0, levels=5):
    """Heavy bid side — 2x more bid volume than ask."""
    bid_prices = [price - i * 0.1 for i in range(levels)]
    ask_prices = [price + 0.1 + i * 0.1 for i in range(levels)]
    bid_vols = [20.0] * levels  # 100 total
    ask_vols = [5.0] * levels  # 25 total → ratio = 4.0
    return make_depth(bid_prices, bid_vols, ask_prices, ask_vols)


# ═══════════════════════════════════════════════════════════════
# 1. BASIC PARSING
# ═══════════════════════════════════════════════════════════════


class TestParsing:
    def test_nested_format(self):
        depth = make_depth(
            [100, 99.9],
            [10, 10],
            [100.1, 100.2],
            [10, 10],
            nested=True,
        )
        result = OrderBookAnalyzer.analyze(depth)
        assert result["bid_volume"] == 20.0
        assert result["ask_volume"] == 20.0

    def test_missing_bids(self):
        result = OrderBookAnalyzer.analyze({"asks": [["100", "10", 1000]]})
        assert result["confidence_modifier"] == 0.0


# ═══════════════════════════════════════════════════════════════
# 2. IMBALANCE RATIO
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# 3. SPREAD CALCULATION
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# 4. WALL DETECTION
# ═══════════════════════════════════════════════════════════════


class TestWallDetection:
    def test_both_walls(self):
        depth = make_depth(
            [100, 99.9, 99.8],
            [200, 5, 5],  # avg=70, 200 > 70*3=210? No. Use bigger.
            [100.1, 100.2, 100.3],
            [5, 5, 200],  # same
        )
        # avg_bid = 210/3 = 70, 200 > 70*3=210? No. Let's use [500, 5, 5]: avg=170, 500>510? No.
        # Need single level > 3x avg. With [1000, 1, 1]: avg=334, 1000>1002? No.
        # The wall IS the average. Use more levels: [100, 1, 1, 1, 1]: avg=20.8, 100>62.4 YES.
        depth = make_depth(
            [100, 99.9, 99.8, 99.7, 99.6],
            [100, 1, 1, 1, 1],  # avg=20.8, 100 > 62.4
            [100.1, 100.2, 100.3, 100.4, 100.5],
            [1, 1, 1, 1, 100],  # avg=20.8, 100 > 62.4
        )
        result = OrderBookAnalyzer.analyze(depth)
        assert result["bid_wall"] is True
        assert result["ask_wall"] is True


# ═══════════════════════════════════════════════════════════════
# 5. CONFIDENCE MODIFIER — BUY SIGNALS
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# 6. CONFIDENCE MODIFIER — SELL SIGNALS
# ═══════════════════════════════════════════════════════════════


class TestModifierSell:
    def test_bullish_book_reduces_sell(self):
        """Don't sell into strength — strong bids should reduce sell confidence."""
        depth = bullish_depth()
        result = OrderBookAnalyzer.analyze(depth, signal_action="SELL")
        assert result["confidence_modifier"] == -0.035


# ═══════════════════════════════════════════════════════════════
# 7. CONFIDENCE MODIFIER — HOLD SIGNALS
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# 8. EDGE CASES
# ═══════════════════════════════════════════════════════════════


class TestEdgeCases:
    def test_zero_ask_volume_no_crash(self):
        """Zero ask volume should not cause division by zero."""
        depth = {
            "bids": [["100", "10", "1000"]],
            "asks": [["100.1", "0", "1000"]],
        }
        result = OrderBookAnalyzer.analyze(depth)
        assert result["ask_volume"] == 0.0
        # imbalance_ratio defaults to 1.0 when ask_volume is 0
        assert result["imbalance_ratio"] == 1.0


# ═══════════════════════════════════════════════════════════════
# 9. TOTAL MODIFIER CAP — exercises OrderBookAnalyzer.analyze()
#    with extreme order books to verify MAX_BOOK_MODIFIER cap,
#    plus the agent-level clamp formula: max(0.0, min(1.0, conf + mod))
# ═══════════════════════════════════════════════════════════════


class TestTotalModifierCap:
    def test_extreme_bullish_buy_capped_at_max(self):
        """Massively lopsided bid book on BUY must not exceed MAX_BOOK_MODIFIER (+0.07)."""
        depth = make_depth(
            [100, 99, 98, 97, 96],
            [10000, 10000, 10000, 10000, 10000],
            [101, 102, 103, 104, 105],
            [1, 1, 1, 1, 1],
        )
        result = OrderBookAnalyzer.analyze(depth, signal_action="BUY")
        assert result["confidence_modifier"] > 0
        assert result["confidence_modifier"] <= OrderBookAnalyzer.MAX_BOOK_MODIFIER

    def test_extreme_bearish_buy_capped_at_neg_max(self):
        """Massively lopsided ask book on BUY must not go below -MAX_BOOK_MODIFIER (-0.07)."""
        depth = make_depth(
            [100, 99, 98, 97, 96],
            [1, 1, 1, 1, 1],
            [101, 102, 103, 104, 105],
            [10000, 10000, 10000, 10000, 10000],
        )
        result = OrderBookAnalyzer.analyze(depth, signal_action="BUY")
        assert result["confidence_modifier"] < 0
        assert result["confidence_modifier"] >= -OrderBookAnalyzer.MAX_BOOK_MODIFIER

    def test_extreme_bearish_sell_capped_at_max(self):
        """Massively lopsided ask book on SELL must not exceed MAX_BOOK_MODIFIER (+0.07)."""
        depth = make_depth(
            [100, 99, 98, 97, 96],
            [1, 1, 1, 1, 1],
            [101, 102, 103, 104, 105],
            [10000, 10000, 10000, 10000, 10000],
        )
        result = OrderBookAnalyzer.analyze(depth, signal_action="SELL")
        assert result["confidence_modifier"] > 0
        assert result["confidence_modifier"] <= OrderBookAnalyzer.MAX_BOOK_MODIFIER


# ═══════════════════════════════════════════════════════════════
# TEST RUNNER
# ═══════════════════════════════════════════════════════════════


class TestSpread:
    def test_spread_bps(self):
        depth = make_depth(
            [99.95],
            [10],
            [100.05],
            [10],
        )
        result = OrderBookAnalyzer.analyze(depth)
        # Spread = 0.10, mid = 100.0, bps = 0.10/100.0 * 10000 = 10.0
        assert result["spread_bps"] == 10.0


class TestRule2BtcRecovery:
    def test_btc_up_sol_down_boosts_confidence(self):
        coord = CrossPairCoordinator(PAIRS)
        states = {
            "BTC/USDC": make_state("TREND_UP"),
            "SOL/USDC": make_state("TREND_DOWN", confidence=0.4),
            "SOL/BTC": make_state("RANGING"),
        }
        overrides = coord.get_overrides(states)
        assert "SOL/USDC" in overrides
        assert overrides["SOL/USDC"]["action"] == "ADJUST"
        assert overrides["SOL/USDC"]["signal"] == "HOLD"
        assert overrides["SOL/USDC"]["confidence_adj"] == 0.55  # 0.4 + 0.15, action unchanged
