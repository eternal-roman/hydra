"""Orders."""

from __future__ import annotations

import contextlib
import inspect
import io
import os
import re
import tempfile
import time
import unittest
from unittest import mock

import pytest

import hydra_agent
from hydra_agent import (
    UNCONFIRMED_PLACEMENT_GRACE_S,
    HydraAgent,
    _apply_buy_limit_offset,
    _buy_limit_offset_bps,
    order_reprice_settings,
    placement_outcome_unknown,
    resting_order_decision,
)
from hydra_engine import SIZING_COMPETITION, CrossPairCoordinator, HydraEngine
from hydra_kraken_cli import KrakenCLI
from hydra_streams import FakeExecutionStream, FakeTickerStream

# ── one inflight ──
# One working order per pair, and a fill must dirty the snapshot.


def _agent(port: int) -> HydraAgent:
    agent = HydraAgent(
        pairs=["BTC/USD"],
        initial_balance=1000.0,
        interval_seconds=1,
        duration_seconds=1,
        ws_port=port,
        demo=True,
    )
    agent.brain = None
    return agent


def _placed(agent: HydraAgent, side: str = "BUY", oid: str = "OID-1") -> dict:
    eng = agent.engines["BTC/USD"]
    flat = eng.snapshot_position()
    return {
        "pair": "BTC/USD",
        "side": side,
        "order_ref": {"order_id": oid, "order_userref": 7},
        "intent": {"amount": 0.01, "limit_price": 100.0},
        "pre_trade_snapshot": flat,
        "lifecycle": {
            "state": "PLACED",
            "vol_exec": 0.0,
            "avg_fill_price": None,
            "fee_quote": 0.0,
            "final_at": None,
            "terminal_reason": None,
            "exec_ids": [],
        },
    }


def test_resting_decision_table():
    assert resting_order_decision(None, "BUY") == "place"
    assert resting_order_decision("BUY", "BUY") == "skip"
    assert resting_order_decision("BUY", "HOLD") == "skip"
    assert resting_order_decision("SELL", "SELL") == "skip"
    assert resting_order_decision("BUY", "SELL") == "cancel"
    assert resting_order_decision("SELL", "BUY") == "cancel"


def test_same_side_does_not_execute_or_cancel():
    agent = _agent(18791)
    eng = agent.engines["BTC/USD"]
    eng.position.size = 0.25
    entry = _placed(agent, "BUY")
    # Snapshot inside the row is the flat book taken before this phantom.
    agent.order_journal.append(entry)
    assert agent._hold_for_resting_order("BTC/USD", "BUY") is True
    assert entry["lifecycle"]["state"] == "PLACED"
    assert eng.position.size == 0.25


def test_opposite_on_paper_restores_snapshot_and_does_not_place():
    agent = _agent(18792)
    eng = agent.engines["BTC/USD"]
    entry = _placed(agent, "BUY")
    agent.order_journal.append(entry)
    eng.position.size = 0.25
    eng.position.avg_entry = 100.0
    assert agent._hold_for_resting_order("BTC/USD", "SELL") is True
    assert eng.position.size == 0.0
    assert entry["lifecycle"]["state"] == "CANCELLED_UNFILLED"
    assert agent._books_dirty is True
    # The row is terminal, so the next tick may trade.
    assert agent._hold_for_resting_order("BTC/USD", "SELL") is False


def test_live_cancel_is_sent_once_and_does_not_roll_back_early():
    agent = _agent(18793)
    agent.paper = False
    eng = agent.engines["BTC/USD"]
    entry = _placed(agent, "BUY", oid="OID-LIVE")
    agent.order_journal.append(entry)
    eng.position.size = 0.25
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch("hydra_agent.KrakenCLI.cancel_order", return_value={"count": 1}) as cancel,
    ):
        assert agent._hold_for_resting_order("BTC/USD", "SELL") is True
        assert agent._hold_for_resting_order("BTC/USD", "SELL") is True
    assert cancel.call_count == 1
    assert cancel.call_args[0][0] == "OID-LIVE"
    # Live books wait for the execution stream. The phantom stays until then.
    assert eng.position.size == 0.25
    assert entry["lifecycle"]["state"] == "PLACED"


def test_place_order_refuses_stack_without_a_failure_row():
    agent = _agent(18794)
    agent.order_journal.append(_placed(agent, "BUY"))
    before = len(agent.order_journal)
    ok = agent._place_order(
        "BTC/USD",
        {"action": "BUY", "amount": 0.01, "price": 100.0, "confidence": 0.9},
        {},
    )
    assert ok is False
    assert len(agent.order_journal) == before
    assert agent.order_journal[-1]["lifecycle"]["state"] == "PLACED"


def test_dashboard_journal_keeps_a_working_order_behind_failures():
    agent = _agent(18795)
    agent.order_journal.append(_placed(agent, "BUY", oid="WORKING"))
    for i in range(25):
        agent.order_journal.append(
            {
                "pair": "BTC/USD",
                "side": "BUY",
                "lifecycle": {"state": "PLACEMENT_FAILED"},
                "order_ref": {"order_id": f"F{i}"},
            }
        )
    rows = agent._journal_for_dashboard(20)
    ids = [(e.get("order_ref") or {}).get("order_id") for e in rows]
    assert "WORKING" in ids
    assert len(rows) == 21


def test_book_change_checkpoints_snapshot_without_a_new_row():
    agent = _agent(18796)
    saved = []
    agent._save_snapshot = lambda: saved.append(True)
    agent._books_dirty = True
    start = len(agent.order_journal)
    agent._checkpoint_tick(start, tick=1)
    assert saved == [True]
    assert agent._books_dirty is False
    agent._checkpoint_tick(start, tick=1)
    assert saved == [True]


def test_fill_event_dirties_the_book():
    agent = _agent(18797)
    eng = agent.engines["BTC/USD"]
    entry = _placed(agent, "BUY", oid="OID-FILL")
    agent.order_journal.append(entry)
    agent._books_dirty = False
    agent._apply_execution_event(
        {
            "journal_index": 0,
            "order_id": "OID-FILL",
            "state": "CANCELLED_UNFILLED",
            "vol_exec": 0.0,
            "avg_fill_price": None,
            "fee_quote": 0.0,
            "engine_ref": eng,
            "pre_trade_snapshot": entry["pre_trade_snapshot"],
            "pair": "BTC/USD",
            "side": "BUY",
            "placed_amount": 0.01,
            "terminal_reason": "test",
            "exec_ids": [],
        }
    )
    assert agent._books_dirty is True
    assert entry["lifecycle"]["state"] == "CANCELLED_UNFILLED"


def _force_signal(agent: HydraAgent, action: str) -> None:
    for pair, engine in agent.engines.items():
        real = engine.tick

        def patched(*a, _real=real, **kw):
            state = _real(*a, **kw)
            if state:
                state["signal"] = {
                    "action": action,
                    "confidence": 0.95,
                    "reason": "forced by test",
                    "strategy": "MOMENTUM",
                }
            return state

        engine.tick = patched


def test_run_loop_does_not_execute_while_an_order_is_working():
    agent = _agent(18798)
    agent.order_journal.append(_placed(agent, "BUY", oid="OID-RUN"))
    _force_signal(agent, "BUY")
    calls = []
    engine = agent.engines["BTC/USD"]
    real_execute = engine.execute_signal

    def spy(*a, **kw):
        calls.append(kw.get("action") if "action" in kw else (a[0] if a else None))
        return real_execute(*a, **kw)

    engine.execute_signal = spy
    with mock.patch.object(agent, "_save_snapshot"):
        agent.run()
    assert calls == []
    assert agent.order_journal[0]["lifecycle"]["state"] == "PLACED"


@pytest.mark.parametrize("action", ["BUY", "SELL"])
def test_run_loop_still_executes_when_nothing_is_resting(action):
    agent = _agent(18799 if action == "BUY" else 18800)
    _force_signal(agent, action)
    calls = []
    engine = agent.engines["BTC/USD"]
    real_execute = engine.execute_signal

    def spy(*a, **kw):
        calls.append(kw.get("action") if "action" in kw else (a[0] if a else None))
        return real_execute(*a, **kw)

    engine.execute_signal = spy
    with mock.patch.object(agent, "_save_snapshot"):
        agent.run()
    assert action in calls


# ── order hygiene ──
# Working-order hygiene: ambiguous placements, stuck rows, stale orders.


PAIR = "BTC/USD"
_STATE = tempfile.TemporaryDirectory(prefix="hydra-orders-")


def _agent_order_hygiene():
    agent = HydraAgent.__new__(HydraAgent)
    agent.pairs = [PAIR]
    agent.paper = False
    agent.demo = False
    agent.mode = "competition"
    agent.brain = None
    agent.engines = {
        PAIR: HydraEngine(initial_balance=1000.0, asset=PAIR, sizing=SIZING_COMPETITION)
    }
    agent.order_journal = []
    agent._cancel_sent_ids = set()
    agent._books_dirty = False
    agent._userref_counter = 1000
    agent._portfolio_max_drawdown_pct = 0.0
    agent._unconfirmed_since = {}
    agent._requery_ids = set()
    agent.execution_stream = FakeExecutionStream()
    agent.ticker_stream = FakeTickerStream([PAIR])
    agent.ticker_stream.inject(PAIR, {"bid": 179.9, "ask": 180.1, "last": 180.0})
    agent._cached_balance = {"USD": 1000.0}
    agent._cached_free_balance = {"USD": 1000.0}
    agent.balance_stream = None
    agent.triangle = None
    agent.coordinator = CrossPairCoordinator([PAIR])
    agent._snapshot_dir = tempfile.mkdtemp(dir=_STATE.name)
    eng = agent.engines[PAIR]
    for i in range(80):
        px = 100.0 + i
        eng.ingest_candle(
            {
                "open": px - 0.5,
                "high": px + 1.5,
                "low": px - 1.5,
                "close": px,
                "volume": 10.0,
                "timestamp": 1_700_000_000 + i * 3600,
            }
        )
    return agent


def _place_buy(agent):
    eng = agent.engines[PAIR]
    snap = eng.snapshot_position()
    trade = eng.execute_signal("BUY", 0.9, reason="test entry", strategy="MOMENTUM")
    assert trade is not None
    state = {"regime": "TREND_UP", "strategy": "MOMENTUM", "_pre_trade_snapshot": snap}
    last = {
        "action": trade.action,
        "price": trade.price,
        "amount": round(trade.amount, 8),
        "reason": trade.reason,
        "confidence": trade.confidence,
    }
    ok = agent._place_order(PAIR, last, state)
    if not ok:
        eng.restore_position(snap)
    return ok


def _timeout_run(placed):
    def fake_run(args, timeout=20, retries=None):
        if args[:2] == ["order", "buy"]:
            if "--validate" in args:
                return {"descr": {"order": "validated"}}
            placed.append(int(args[args.index("--userref") + 1]))
            return {
                "error": "Command timed out",
                "error_category": "transport_timeout",
                "retryable": True,
            }
        raise AssertionError(f"unexpected CLI call {args}")

    return fake_run


def test_placement_outcome_classification():
    assert placement_outcome_unknown({"error": "x", "error_category": "transport_timeout"})
    assert placement_outcome_unknown({"error": "x", "error_category": "network"})
    assert not placement_outcome_unknown(
        {"error": "EOrder:Post only order", "error_category": "api"}
    )
    assert not placement_outcome_unknown({"error": "x", "error_category": "transport_spawn"})
    assert not placement_outcome_unknown({"txid": ["O1"]})


def test_an_accepted_order_survives_a_kill_before_the_tick_ends():
    agent = _agent_order_hygiene()
    accepted = {"txid": ["OID-KILLED"]}
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "_run", return_value=accepted),
        mock.patch.object(agent, "_save_snapshot") as snapshot,
    ):
        assert _place_buy(agent) is True
    snapshot.assert_not_called()  # another pair may hold a trade not placed yet

    # Killed here: no checkpoint ran. The restart has only the journal file.
    restarted = _agent_order_hygiene()
    restarted._snapshot_dir = agent._snapshot_dir
    restarted._merge_order_journal()
    eng = restarted.engines[PAIR]
    assert restarted._resting_entry(PAIR)["order_ref"]["order_id"] == "OID-KILLED"
    amount = restarted.order_journal[-1]["intent"]["amount"]

    def query(args, **_kw):
        fill = {"status": "closed", "vol_exec": str(amount), "price": "179.9", "fee": "0"}
        return {"OID-KILLED": fill}

    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "_run", side_effect=query),
    ):
        restarted._reconcile_stale_placed()
    assert eng.position.size == pytest.approx(amount)  # booked once
    assert eng.position.avg_entry == pytest.approx(179.9)
    assert restarted._resting_entry(PAIR) is None


def test_timeout_keeps_a_blocking_row_and_never_double_places():
    agent = _agent_order_hygiene()
    eng = agent.engines[PAIR]
    placed = []
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "_run", side_effect=_timeout_run(placed)),
    ):
        assert _place_buy(agent) is True
        size_after = eng.position.size
        row = agent.order_journal[-1]
        assert row["lifecycle"]["state"] == "PLACED"
        assert row["lifecycle"]["unconfirmed"] is True
        assert row["order_ref"]["order_userref"] == placed[0]
        assert size_after > 0  # optimistic book kept, not rolled back
        assert agent._resting_entry(PAIR) is row
        # A second attempt on the same pair is refused before any CLI call.
        before = len(placed)
        trade = {
            "action": "BUY",
            "price": 180.0,
            "amount": 0.1,
            "reason": "again",
            "confidence": 0.9,
        }
        assert agent._place_order(PAIR, trade, {}) is False
        assert len(placed) == before
    assert agent.execution_stream.is_tracking(userref=placed[0])


def test_stream_names_the_order_and_its_fill_is_applied():
    agent = _agent_order_hygiene()
    eng = agent.engines[PAIR]
    placed = []
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "_run", side_effect=_timeout_run(placed)),
    ):
        _place_buy(agent)
    uref = placed[0]
    row = agent.order_journal[-1]
    amount = row["intent"]["amount"]
    stream = agent.execution_stream
    stream.inject_event({"order_id": "OREAL", "order_userref": uref, "order_status": "new"})
    assert stream.drain_events() == []
    assert stream.learned_order_id(uref) == "OREAL"
    agent._resolve_unconfirmed_placements()
    assert row["order_ref"]["order_id"] == "OREAL"
    assert "unconfirmed" not in row["lifecycle"]
    stream.inject_event(
        {
            "order_id": "OREAL",
            "order_userref": uref,
            "order_status": "filled",
            "exec_id": "E1",
            "last_qty": amount,
            "last_price": 179.5,
            "fees": [{"qty": 0.0}],
        }
    )
    for ev in stream.drain_events():
        agent._apply_execution_event(ev)
    assert row["lifecycle"]["state"] == "FILLED"
    assert eng.position.avg_entry == pytest.approx(179.5)


def test_terminal_event_finds_a_row_that_still_has_no_txid():
    agent = _agent_order_hygiene()
    placed = []
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "_run", side_effect=_timeout_run(placed)),
    ):
        _place_buy(agent)
    row = agent.order_journal[-1]
    stream = agent.execution_stream
    # Kraken cancels it (post-only would cross) before any "new" was read.
    stream.inject_event(
        {
            "order_id": "OREJ",
            "order_userref": placed[0],
            "order_status": "canceled",
            "reason": "Post only order",
        }
    )
    events = stream.drain_events()
    assert len(events) == 1 and events[0]["userref"] == placed[0]
    agent._apply_execution_event(events[0])
    assert row["lifecycle"]["state"] == "CANCELLED_UNFILLED"
    assert row["order_ref"]["order_id"] == "OREJ"
    assert agent.engines[PAIR].position.size == 0.0


def test_silence_through_the_grace_window_means_not_accepted():
    """A quiet stream that was up for the whole grace window rejects.

    The clock stays above zero. Subtracting the grace window from a live
    monotonic() is non-positive on a freshly booted CI runner, and a
    non-positive stream start is the unset-start sentinel, so the row
    correctly stays PLACED.
    """
    agent = _agent_order_hygiene()
    stream = agent.execution_stream
    clock = {"t": UNCONFIRMED_PLACEMENT_GRACE_S + 1_000.0}

    def monotonic():
        return clock["t"]

    placed = []
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch("hydra_agent.time.monotonic", side_effect=monotonic),
        mock.patch.object(KrakenCLI, "_run", side_effect=_timeout_run(placed)),
    ):
        stream._started_at = monotonic() - 10.0
        _place_buy(agent)
        uref = placed[0]
        row = agent.order_journal[-1]
        agent._resolve_unconfirmed_placements()
        assert row["lifecycle"]["state"] == "PLACED"
        clock["t"] += UNCONFIRMED_PLACEMENT_GRACE_S + 1.0
        agent._resolve_unconfirmed_placements()
    assert row["lifecycle"]["state"] == "REJECTED"
    assert agent.engines[PAIR].position.size == 0.0
    assert agent._resting_entry(PAIR) is None
    assert not stream.is_tracking(userref=uref)


def test_a_stream_restart_inside_the_window_keeps_the_row_blocking():
    agent = _agent_order_hygiene()
    stream = agent.execution_stream
    placed = []
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "_run", side_effect=_timeout_run(placed)),
    ):
        _place_buy(agent)
    uref = placed[0]
    agent._unconfirmed_since[uref] -= UNCONFIRMED_PLACEMENT_GRACE_S + 1.0
    stream._started_at = time.monotonic()  # (re)connected after the send
    agent._resolve_unconfirmed_placements()
    assert agent.order_journal[-1]["lifecycle"]["state"] == "PLACED"


def test_restored_unconfirmed_row_is_held_and_warned_once(capsys):
    agent = _agent_order_hygiene()
    agent.order_journal.append(
        {
            "pair": PAIR,
            "side": "BUY",
            "placed_at": "2026-10-01T00:00:00+00:00",
            "intent": {"amount": 0.1, "paper": False},
            "order_ref": {"order_userref": 4242, "order_id": None},
            "lifecycle": {"state": "PLACED", "unconfirmed": True},
        }
    )
    agent._resolve_unconfirmed_placements()
    agent._resolve_unconfirmed_placements()
    out = capsys.readouterr().out
    assert out.count("carried over from an earlier session") == 1
    assert agent.order_journal[-1]["lifecycle"]["state"] == "PLACED"


def test_duplicate_terminal_event_is_ignored():
    agent = _agent_order_hygiene()
    eng = agent.engines[PAIR]
    eng.position.size = 0.5
    eng.position.avg_entry = 150.0
    row = {
        "pair": PAIR,
        "side": "BUY",
        "intent": {"amount": 0.5},
        "order_ref": {"order_userref": 7, "order_id": "OX"},
        "lifecycle": {"state": "FILLED"},
        "pre_trade_snapshot": {"balance": 1000.0, "position_size": 0.0, "position_avg_entry": 0.0},
    }
    agent.order_journal.append(row)
    agent._apply_execution_event(
        {
            "order_id": "OX",
            "journal_index": 0,
            "engine_ref": eng,
            "pre_trade_snapshot": row["pre_trade_snapshot"],
            "placed_amount": 0.5,
            "pair": PAIR,
            "side": "BUY",
            "state": "CANCELLED_UNFILLED",
            "vol_exec": 0.0,
            "avg_fill_price": None,
            "fee_quote": 0.0,
            "terminal_reason": "late duplicate",
            "exec_ids": [],
            "timestamp": None,
        }
    )
    assert row["lifecycle"]["state"] == "FILLED"
    assert eng.position.size == 0.5  # not rolled back


def _placed_row(oid, placed_at, side="SELL", limit=200.0, amount=0.5):
    return {
        "pair": PAIR,
        "side": side,
        "placed_at": placed_at,
        "intent": {"amount": amount, "limit_price": limit, "paper": False},
        "order_ref": {"order_userref": 9, "order_id": oid},
        "lifecycle": {"state": "PLACED"},
        "pre_trade_snapshot": {
            "balance": 900.0,
            "position_size": amount,
            "position_avg_entry": 150.0,
        },
    }


def test_untracked_placed_row_is_requeried_and_finalized():
    agent = _agent_order_hygiene()
    eng = agent.engines[PAIR]
    row = _placed_row("OSTUCK", "2026-10-01T00:00:00+00:00")
    agent.order_journal.append(row)
    eng.balance = 1000.0  # optimistic SELL already booked
    resp = {
        "OSTUCK": {"status": "closed", "vol_exec": 0.5, "price": 199.0, "fee": 0.1, "closetm": 1.0}
    }
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "query_orders", return_value=resp) as q,
    ):
        agent._requery_stale_placed(tick=1)
    q.assert_called_once()
    assert row["lifecycle"]["state"] == "FILLED"
    assert agent._resting_entry(PAIR) is None


def test_tracked_young_row_is_not_requeried_off_cycle():
    agent = _agent_order_hygiene()
    row = _placed_row("OLIVE", "2099-01-01T00:00:00+00:00")
    agent.order_journal.append(row)
    agent.execution_stream.register(
        order_id="OLIVE",
        userref=9,
        journal_index=0,
        pair=PAIR,
        side="SELL",
        placed_amount=0.5,
        engine_ref=agent.engines[PAIR],
        pre_trade_snapshot=None,
    )
    with mock.patch.object(KrakenCLI, "query_orders") as q:
        agent._requery_stale_placed(tick=6)
    q.assert_not_called()


def test_unknown_order_cancel_flags_a_requery():
    agent = _agent_order_hygiene()
    row = _placed_row("OGONE", "2026-10-01T00:00:00+00:00")
    agent.order_journal.append(row)
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(
            KrakenCLI, "cancel_order", return_value={"error": "EOrder:Unknown order"}
        ),
    ):
        agent._cancel_resting_for_opposite(row, "BUY")
    assert "OGONE" in agent._requery_ids


def test_parked_sell_is_cancelled_once_the_market_moves_away(monkeypatch):
    monkeypatch.delenv("HYDRA_ORDER_REPRICE_S", raising=False)
    monkeypatch.delenv("HYDRA_ORDER_REPRICE_BPS", raising=False)
    agent = _agent_order_hygiene()
    agent.ticker_stream.inject(PAIR, {"bid": 189.0, "ask": 190.0, "last": 189.5})
    old = "2026-01-01T00:00:00+00:00"
    agent.order_journal.append(_placed_row("OPARK", old, limit=200.0))
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "cancel_order", return_value={"count": 1}) as c,
    ):
        agent._reprice_stale_resting()
    c.assert_called_once_with("OPARK")


def test_reprice_respects_age_distance_and_kill_switch(monkeypatch):
    agent = _agent_order_hygiene()
    agent.ticker_stream.inject(PAIR, {"bid": 199.0, "ask": 199.9, "last": 199.5})
    old = "2026-01-01T00:00:00+00:00"
    agent.order_journal.append(_placed_row("ONEAR", old, limit=200.0))
    with mock.patch.object(KrakenCLI, "cancel_order") as c:
        agent._reprice_stale_resting()  # only 5 bps away
    c.assert_not_called()
    agent.order_journal[-1]["placed_at"] = "2099-01-01T00:00:00+00:00"
    agent.ticker_stream.inject(PAIR, {"bid": 150.0, "ask": 151.0, "last": 150.5})
    with mock.patch.object(KrakenCLI, "cancel_order") as c:
        agent._reprice_stale_resting()  # far away but too young
    c.assert_not_called()
    agent.order_journal[-1]["placed_at"] = old
    monkeypatch.setenv("HYDRA_ORDER_REPRICE_S", "0")
    with mock.patch.object(KrakenCLI, "cancel_order") as c:
        agent._reprice_stale_resting()
    c.assert_not_called()


def test_reprice_settings_parse_defensively(monkeypatch):
    monkeypatch.setenv("HYDRA_ORDER_REPRICE_S", "nan")
    monkeypatch.setenv("HYDRA_ORDER_REPRICE_BPS", "-3")
    assert order_reprice_settings() == (900.0, 15.0)


def test_txid_less_success_is_adopted_from_the_stream_never_rejected():
    agent = _agent_order_hygiene()
    stream = agent.execution_stream
    stream._started_at = time.monotonic() - 1000.0

    def fake_run(args, timeout=20, retries=None):
        if args[:2] == ["order", "buy"]:
            if "--validate" in args:
                return {"descr": {"order": "validated"}}
            return {"descr": {"order": "buy"}}  # success, but no txid
        raise AssertionError(f"unexpected CLI call {args}")

    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "_run", side_effect=fake_run),
    ):
        assert _place_buy(agent) is True
    row = agent.order_journal[-1]
    uref = row["order_ref"]["order_userref"]
    assert row["order_ref"]["order_id"] is None
    assert row["lifecycle"]["accepted_without_txid"] is True
    agent._resolve_unconfirmed_placements()  # silent stream: hold, never reject
    assert row["lifecycle"]["state"] == "PLACED"
    stream.inject_event({"order_id": "OLATE", "order_userref": uref, "order_status": "new"})
    stream.drain_events()
    agent._resolve_unconfirmed_placements()
    assert row["order_ref"]["order_id"] == "OLATE"
    assert "accepted_without_txid" not in row["lifecycle"]


# ── buy limit offset ──
# Tests for the regime-gated BUY limit offset (hydra_agent).


class BuyLimitOffsetBpsTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("HYDRA_BUY_OFFSET_DISABLED", None)

    # ── Table lookup correctness ─────────────────────────────────

    # ── No-offset regimes (the caveat — avoid missing fills) ─────

    # ── Safe fallbacks ───────────────────────────────────────────

    def test_none_regime_returns_zero(self):
        self.assertEqual(_buy_limit_offset_bps("SOL/USD", None), 0)

    # ── Env-flag kill switch ─────────────────────────────────────

    def test_env_flag_disables_offset(self):
        os.environ["HYDRA_BUY_OFFSET_DISABLED"] = "1"
        try:
            self.assertEqual(_buy_limit_offset_bps("SOL/USD", "TREND_DOWN"), 0)
        finally:
            os.environ.pop("HYDRA_BUY_OFFSET_DISABLED", None)


class ApplyBuyLimitOffsetTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("HYDRA_BUY_OFFSET_DISABLED", None)

    def test_sol_usd_trend_down_drops_price_by_20bps(self):
        # SOL/USD price_decimals=2 -> rounds to 2dp
        bid = 200.00
        adj, bps = _apply_buy_limit_offset("SOL/USD", bid, "TREND_DOWN")
        # 200.00 * (1 - 0.0020) = 199.60
        self.assertEqual(bps, 20)
        self.assertAlmostEqual(adj, 199.60, places=2)


# ── rest floor spacing ──
# Kraken 2s REST-floor spacing in the order path (audit-2026-05-28 #3).


def test_place_order_spaces_validate_and_live_placement():
    src = inspect.getsource(hydra_agent.HydraAgent._place_order)
    sleeps = [m.start() for m in re.finditer(r"time\.sleep\(KRAKEN_REST_FLOOR_S\)", src)]
    # One floor sleep before validate, one before the live placement.
    assert len(sleeps) >= 2, (
        "expected >=2 KRAKEN_REST_FLOOR_S sleeps in _place_order "
        f"(before validate AND before placement), found {len(sleeps)}"
    )

    validate_pos = src.find("validate=True")
    place_pos = src.find("userref=userref")  # live placement passes the userref
    assert validate_pos != -1, "could not locate the validate call"
    assert place_pos != -1, "could not locate the live placement call"
    assert validate_pos < place_pos, "validate must precede live placement"

    # A REST-floor sleep must sit between the validate call and the placement.
    assert any(validate_pos < s < place_pos for s in sleeps), (
        "no KRAKEN_REST_FLOOR_S sleep between validate and live placement — "
        "the two REST calls could fire inside the 2s floor"
    )


# ── status gate ──
# HYDRA Status Gate Test Suite


def _make_agent(paper=False):
    """Minimal HydraAgent with just enough state for _check_exchange_status_gate."""
    agent = object.__new__(HydraAgent)
    agent.paper = paper
    agent._last_kraken_status = None
    return agent


def _stub_system_status(response):
    original = KrakenCLI.system_status

    class Recorder:
        calls = 0

    def fake():
        Recorder.calls += 1
        return response

    KrakenCLI.system_status = staticmethod(fake)
    return original, Recorder


def _restore(original):
    KrakenCLI.system_status = staticmethod(original)


def _run_gate(agent):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        should_skip = agent._check_exchange_status_gate()
    return should_skip, buf.getvalue()


class TestStatusGate:
    def test_tick_skips_during_maintenance(self):
        agent = _make_agent(paper=False)
        orig, _ = _stub_system_status({"status": "maintenance", "timestamp": "..."})
        try:
            skip, log = _run_gate(agent)
            assert skip, "should skip when status is maintenance"
            assert agent._last_kraken_status == "maintenance"
            assert "maintenance" in log
            assert "skipping tick" in log
        finally:
            _restore(orig)

    def test_tick_skips_during_cancel_only(self):
        agent = _make_agent(paper=False)
        orig, _ = _stub_system_status({"status": "cancel_only", "timestamp": "..."})
        try:
            skip, log = _run_gate(agent)
            assert skip, "should skip when status is cancel_only"
            assert "cancel_only" in log
        finally:
            _restore(orig)

    def test_degradation_on_status_error(self):
        """API error should degrade to online — never block ticks."""
        agent = _make_agent(paper=False)
        orig, _ = _stub_system_status({"error": "Command timed out", "retryable": True})
        try:
            skip, _ = _run_gate(agent)
            assert not skip, "should NOT skip on API error (graceful degradation)"
            assert agent._last_kraken_status == "online"
        finally:
            _restore(orig)

    def test_paper_mode_skips_status_check(self):
        """Paper mode should never call system_status."""
        agent = _make_agent(paper=True)
        orig, rec = _stub_system_status({"status": "maintenance"})
        try:
            skip, _ = _run_gate(agent)
            assert not skip, "paper mode should never skip"
            assert rec.calls == 0, "system_status should not be called in paper mode"
            assert agent._last_kraken_status is None
        finally:
            _restore(orig)

    def test_transition_maintenance_to_online_logs_recovery(self):
        """Should log 'back online' once when transitioning from maintenance."""
        agent = _make_agent(paper=False)

        orig, _ = _stub_system_status({"status": "maintenance"})
        try:
            skip1, log1 = _run_gate(agent)
            assert skip1
            assert "skipping tick" in log1
        finally:
            _restore(orig)

        orig2, _ = _stub_system_status({"status": "online"})
        try:
            skip2, log2 = _run_gate(agent)
            assert not skip2
            assert "back online" in log2
            assert "maintenance" in log2
        finally:
            _restore(orig2)
