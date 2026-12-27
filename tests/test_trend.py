"""The daily trend: decisions, sizing, rails, persistence, live routing.

What it earns is in research/EVIDENCE.md. These tests prove the code trades
the rule that was measured, and nothing else.
"""

import json
import math
import random
import types

import pytest

import hydra_agent
from hydra_agent import HydraAgent
from hydra_backtest import BacktestConfig, BacktestRunner
from hydra_engine import SIZING_COMPETITION, HydraEngine
from hydra_history_store import CandleRow, HistoryStore
from tools.strategy_lab import Bar, trend as lab_trend

DAY = 86_400
D0 = 18_000


def tape(n=900, seed=3):
    """Daily closes with bull and bear legs."""
    rng, px, out = random.Random(seed), 20_000.0, []
    for i in range(n):
        px *= math.exp((0.006 if (i // 120) % 2 else -0.004) + rng.gauss(0, 0.025))
        out.append(px)
    return out


def bar(engine, day, close, hour=1):
    ts = day * DAY + hour * 3600.0
    engine.ingest_candle(
        {"open": close, "high": close, "low": close, "close": close, "volume": 1.0, "timestamp": ts}
    )


def make(closes, asset="BTC/USD", cash=10_000.0, **kw):
    e = HydraEngine(cash, asset, sizing=dict(SIZING_COMPETITION), **kw)
    e.intraday_entries = False
    e.seed_daily_closes([{"timestamp": (D0 + i) * DAY, "close": c} for i, c in enumerate(closes)])
    return e


def rising(n=300, step=1.004):
    return [10_000.0 * step**i * (1.004 if i % 2 else 1.0) for i in range(n)]


def reference(closes):
    """Long or not after each close. The lab wrote the rule independently."""
    bars = [Bar(D0 + i, c, c, c, c, 1.0) for i, c in enumerate(closes)]
    return [w > 0 for w in lab_trend(bars)]


def step(e):
    """One live-style cycle: decide, then execute the signal as given."""
    state = e.tick(generate_only=True)
    s = state["signal"]
    return state, e.execute_signal(s["action"], s["confidence"], s["reason"], state["strategy"])


# ── decisions ────────────────────────────────────────────────────


def test_matches_an_independent_reference_day_by_day():
    closes = tape(420)
    e, want = make(closes[:210]), reference(closes)
    flips = 0
    for i in range(210, 420):
        # The bar's own close is the forming day: only closes before it count.
        bar(e, D0 + i, closes[i])
        assert e.daily_trend_long() is want[i - 1], i
        _, trade = step(e)
        assert (e.position.size > 0) is want[i - 1], i
        flips += trade is not None and not trade.reason.startswith(("TREND:trim", "TREND:topup"))
    assert flips >= 2, "the tape never traded, so the comparison proves nothing"


def test_the_forming_day_cannot_move_the_decision():
    e = make(rising())
    bar(e, D0 + 300, 1.0)
    crash = e.daily_trend_score(), e.daily_realized_vol_pct()
    bar(e, D0 + 300, 1e6, hour=2)
    assert crash == (e.daily_trend_score(), e.daily_realized_vol_pct())
    assert e.daily_trend_long() is True


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_plan_names_the_price_that_flips_the_next_day(seed):
    closes = tape(400, seed)
    checked = 0
    for cut in range(230, 400, 17):
        e = make(closes[:cut])
        bar(e, D0 + cut, closes[cut])
        level = e.trend_plan()["enter_above"]
        for nudge, want in ((1.0001, True), (0.9999, False)):
            probe = make(closes[:cut])
            bar(probe, D0 + cut, level * nudge)
            bar(probe, D0 + cut + 1, level)
            assert probe.daily_trend_long() is want, (cut, nudge)
        checked += 1
    assert checked


def test_warmup_blocks_entries_and_never_exits():
    e = make(rising(100))
    assert e.trend_plan() is None and e.daily_trend_long() is None
    for i in range(60):
        bar(e, D0 + 100, 100.0 * 1.004**i, hour=i / 60)
    assert e.execute_signal("BUY", 0.99, "hourly") is None
    e.position.size, e.position.avg_entry = 0.1, 100.0
    assert e.execute_signal("SELL", 0.1, "[CROSS-PAIR] exit") is not None


def test_env_switch_falls_back_to_the_hourly_engine(monkeypatch):
    monkeypatch.setenv("HYDRA_TREND_OVERLAY", "0")
    e = make(rising())
    bar(e, D0 + 300, 1e5)
    assert e.daily_trend_long() is None
    assert e.tick(generate_only=True)["strategy"] != "TREND"


# ── sizing ───────────────────────────────────────────────────────


def test_entry_is_the_cap_scaled_down_by_volatility():
    calm, wild = make(rising()), make([c * (1.08 if i % 2 else 1) for i, c in enumerate(rising())])
    for e in (calm, wild):
        bar(e, D0 + 300, 40_000.0)
        _, trade = step(e)
        vol = e.daily_realized_vol_pct()
        share = 0.40 * min(1.0, max(0.2, e.trend_target_vol / vol))
        assert trade.value == pytest.approx(10_000 * share)
    assert calm.position.size > 2 * wild.position.size


def test_resize_trims_a_winner_after_30_days_and_not_before():
    e = make(rising())
    bar(e, D0 + 300, 40_000.0)
    step(e)
    size = e.position.size
    bar(e, D0 + 329, 90_000.0)
    assert step(e)[1] is None and e.position.size == size
    bar(e, D0 + 330, 90_000.0)
    state, trade = step(e)
    assert state["signal"]["reason"].startswith("TREND:trim") and trade.action == "SELL"
    equity = e.balance + e.position.size * 90_000.0
    share = e.position.size * 90_000.0 / equity
    assert share == pytest.approx(0.40 * e._trend_vol_multiplier())
    assert e.total_trades == 0, "a trim is not a closed trade"
    assert step(e)[1] is None, "re-sized twice"


def test_resize_tops_up_a_shrunken_position_and_skips_small_gaps():
    e = make(rising())
    bar(e, D0 + 300, 33_200.0)
    step(e)
    e.position.size *= 0.95
    bar(e, D0 + 330, 33_200.0)
    assert step(e)[1] is None and e._trend_sized_day == D0 + 330
    e.position.size *= 0.5
    bar(e, D0 + 360, 33_200.0)
    state, trade = step(e)
    assert state["signal"]["reason"].startswith("TREND:topup") and trade.action == "BUY"


def test_a_book_under_the_exchange_minimum_says_so():
    e = make(rising(), cash=5.0)
    bar(e, D0 + 300, 90_000.0)
    state, trade = step(e)
    assert trade is None and state["signal"]["reason"].startswith("TREND:too_small")


def test_a_rolled_back_or_partial_resize_is_still_owed():
    e = make(rising())
    bar(e, D0 + 300, 40_000.0)
    step(e)
    bar(e, D0 + 330, 90_000.0)
    snap = e.snapshot_position()
    _, trade = step(e)
    e.restore_position(snap)
    assert e._trend_resize_due()
    _, trade = step(e)
    e.reconcile_partial_fill(
        side="SELL",
        placed_amount=trade.amount,
        vol_exec=trade.amount * 0.3,
        limit_price=90_000.0,
        pre_trade_snapshot=snap,
    )
    assert e._trend_resize_due()


# ── rails ────────────────────────────────────────────────────────


def test_nothing_outside_the_trend_opens_adds_or_closes():
    up, down = make(rising()), make(rising(step=0.996))
    for e in (up, down):
        bar(e, D0 + 300, e._daily_closes[-1][1])
    assert down.execute_signal("BUY", 1.0, "LLM says buy") is None
    step(up)
    size = up.position.size
    for action in ("BUY", "SELL"):
        assert up.execute_signal(action, 1.0, "[AI OVERRIDE]") is None
    assert up.position.size == size


def test_no_drawdown_ever_halts_or_sells():
    """The operator removed the kill switch: a fall inside the day, a saved
    halt from an older version, and a deep drawdown all leave trading alone."""
    e = make(rising())
    bar(e, D0 + 300, 40_000.0)
    step(e)
    bar(e, D0 + 300, 8_000.0, hour=2)
    state, trade = step(e)
    assert state["signal"]["action"] == "HOLD" and trade is None
    assert state["portfolio"]["max_drawdown_pct"] > 10
    old = {**e.snapshot_runtime(), "halted": True, "halt_reason": "CIRCUIT BREAKER: 15%"}
    old["position"] = {"size": 0.0}
    back = make(rising())
    back.restore_runtime(old)
    bar(back, D0 + 300, 8_100.0, hour=3)
    assert step(back)[1].action == "BUY"


def test_snapshot_round_trip_keeps_the_trend_state():
    e = make(tape(400))
    bar(e, D0 + 400, 30_000.0)
    e._trend_sized_day = D0 + 399
    back = HydraEngine(1.0, "BTC/USD")
    back.restore_runtime(json.loads(json.dumps(e.snapshot_runtime())))
    assert back._trend_reading() == e._trend_reading()
    assert back._don_state == e._don_state and back._trend_sized_day == D0 + 399


# ── backtest: books balance, and the engine trades recorded tape ─


def test_backtest_on_recorded_tape_trades_and_the_books_balance(tmp_path):
    closes, rows = tape(330, seed=9), []
    for i, c in enumerate(closes):
        for h in range(24):
            px = c * (1 + 0.004 * math.sin(h))
            rows.append(CandleRow("BTC/USD", 3600, (D0 + i) * DAY + h * 3600, px, px * 1.004,
                                  px * 0.996, px, 5.0, "kraken_archive"))  # fmt: skip
    db = str(tmp_path / "h.sqlite")
    HistoryStore(db).upsert_candles(rows)
    cfg = BacktestConfig(
        name="t", pairs=("BTC/USD",), initial_balance_per_pair=10_000.0, mode="competition",
        data_source="sqlite",
        data_source_params_json=json.dumps(
            {"db_path": db, "grain_sec": 3600, "start_ts": (D0 + 230) * DAY, "end_ts": (D0 + 329) * DAY}
        ),
    )  # fmt: skip
    runner = BacktestRunner(cfg)
    result = runner.run()
    log = result.trade_log
    kinds = {t["signal_reason"].split("|")[0] for t in log}
    assert result.status == "complete" and {"TREND:enter", "TREND:exit"} <= kinds
    fees = sum(t["fee_paid"] for t in log)
    assert fees == pytest.approx(sum(t["value"] for t in log) * 0.0040)
    flow = sum(t["value"] * (1 if t["side"] == "SELL" else -1) for t in log)
    e = runner.engines["BTC/USD"]
    pending = runner._pending["BTC/USD"]
    if pending is None:
        assert e.balance == pytest.approx(10_000.0 + flow - fees)


# ── live agent ───────────────────────────────────────────────────


@pytest.fixture
def agent(tmp_path, monkeypatch):
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(hydra_agent, "state_dir_for_mode", lambda *a, **k: str(tmp_path))
    return HydraAgent(pairs=["BTC/USD"], initial_balance=10_000.0, demo=True, ws_port=0)


def test_the_agent_sends_a_trend_decision_past_the_llm_and_the_rules(agent):
    agent.brain = types.SimpleNamespace()
    state = {"strategy": "TREND", "signal": {"action": "BUY", "reason": "TREND:enter|"}}
    agent._apply_quant_guardrails = lambda *a: pytest.fail("rules ran on a trend decision")
    out, brain_pairs = agent._route_phase2({"BTC/USD": state})
    assert out == {"BTC/USD": state} and brain_pairs == []
    assert state["signal"]["action"] == "BUY" and state["decision_layer"] == "daily_trend"
    override = {"BTC/USD": {"action": "BUY", "signal": "SELL", "confidence_adj": 1, "reason": "x"}}
    assert agent._apply_cross_pair_overrides({"BTC/USD": state}, override) == []
    assert state["signal"]["action"] == "BUY"


def test_the_agent_uses_the_accounts_own_fee(agent):
    agent._fee_tier_cache = {
        "pair_fees": {"BTC/USD": {"maker_pct": 0.22}, "X/Y": {"maker_pct": None}}
    }
    agent._apply_fee_tier()
    assert agent.engines["BTC/USD"].maker_fee_bps == pytest.approx(22.0)


def test_position_cap_is_saved_applied_and_bounded(agent, tmp_path, monkeypatch):
    import hydra_auth

    monkeypatch.setattr(hydra_auth, "verify_token", lambda t: {"sub": "op"} if t == "ok" else None)
    monkeypatch.setattr(hydra_auth, "get_user", lambda u: {"username": u})
    agent.demo, sizer = False, agent.engines["BTC/USD"].sizer
    preset = sizer.max_position_pct

    def save(cap, jwt="ok"):
        return agent._handle_save_trading_prefs({"jwt": jwt, "position_cap_pct": cap})

    assert not save(60, jwt="bad")["success"]
    for bad in (5, 96, "x", True):
        assert not save(bad)["success"]
    assert save(60) == {"success": True, "position_cap_pct": 60.0, "position_cap_custom": True}
    assert sizer.max_position_pct == pytest.approx(0.60)
    assert hydra_agent.load_trading_prefs(agent._snapshot_dir) == {"position_cap_pct": 60.0}
    assert save(None)["success"] and sizer.max_position_pct == preset


def test_a_saved_kill_switch_is_ignored_out_loud(tmp_path, capsys):
    body = {"drawdown_limit_pct": 15, "cancel_orders_on_exit": True}
    (tmp_path / "hydra_preferences.json").write_text(json.dumps(body), encoding="utf-8")
    assert hydra_agent.load_trading_prefs(str(tmp_path)) == {"position_cap_pct": None}
    assert "ignored" in capsys.readouterr().out


def test_exit_disarms_the_timer_once_and_cancels_nothing(agent, monkeypatch):
    calls = []
    cli = types.SimpleNamespace(cancel_after=lambda s: calls.append(s) or {})  # no cancel-all here
    monkeypatch.setattr(hydra_agent, "KrakenCLI", cli)
    agent._disarm_dead_mans_switch()
    assert calls == []  # paper and demo never touch the exchange
    agent.paper = False
    agent._disarm_dead_mans_switch()
    agent._disarm_dead_mans_switch()
    assert calls == [0]
