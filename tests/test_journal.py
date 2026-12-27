"""Journal."""

import threading
import time
from types import SimpleNamespace
from unittest import mock

from hydra_agent import HydraAgent
from hydra_engine import SIZING_COMPETITION, CrossPairCoordinator, HydraEngine, Strategy
from hydra_kraken_cli import KrakenCLI
from hydra_streams import ExecutionStream, FakeExecutionStream

# ── journal trim ──
# The in-memory journal cap must never evict a working order.


def _row(state, tag):
    return {"placed_at": tag, "pair": "BTC/USD", "lifecycle": {"state": state}}


def _agent(rows, cap):
    a = HydraAgent.__new__(HydraAgent)
    a.ORDER_JOURNAL_CAP = cap
    a.order_journal = list(rows)
    return a


def test_failures_go_first_and_placed_rows_survive():
    rows = (
        [_row("PLACED", "0-working")]
        + [_row("FILLED", f"1-fill-{i}") for i in range(3)]
        + [_row("PLACEMENT_FAILED", f"2-fail-{i}") for i in range(5)]
    )
    a = _agent(rows, cap=4)
    a._trim_journal()
    tags = [r["placed_at"] for r in a.order_journal]
    assert tags == ["0-working", "1-fill-0", "1-fill-1", "1-fill-2"]


def test_oldest_terminal_rows_go_after_failures_but_never_placed():
    rows = [_row("PLACED", "0-working")] + [_row("FILLED", f"1-fill-{i}") for i in range(4)]
    a = _agent(rows, cap=2)
    a._trim_journal()
    tags = [r["placed_at"] for r in a.order_journal]
    assert tags == ["0-working", "1-fill-3"]


def test_under_cap_is_untouched():
    rows = [_row("FILLED", "a"), _row("PLACEMENT_FAILED", "b")]
    a = _agent(rows, cap=5)
    a._trim_journal()
    assert a.order_journal == rows


# ── agent journal persistence ──
# PLACEMENT_FAILED entries must not survive snapshot/rolling persistence.


def _agent_with_journal(entries):
    a = HydraAgent.__new__(HydraAgent)
    a.order_journal = list(entries)
    return a


def test_journal_for_persistence_drops_placement_failed():
    a = _agent_with_journal(
        [
            {"lifecycle": {"state": "FILLED"}},
            {"lifecycle": {"state": "PLACEMENT_FAILED"}},
            {"lifecycle": {"state": "CANCELLED_UNFILLED"}},
            {"lifecycle": {"state": "PARTIALLY_FILLED"}},
            {"lifecycle": {"state": "PLACEMENT_FAILED"}},
        ]
    )
    out = a._journal_for_persistence()
    states = [e["lifecycle"]["state"] for e in out]
    assert "PLACEMENT_FAILED" not in states
    assert states == ["FILLED", "CANCELLED_UNFILLED", "PARTIALLY_FILLED"]


def test_journal_for_persistence_preserves_in_memory():
    """In-memory journal still contains everything; only the persisted view filters."""
    entries = [
        {"lifecycle": {"state": "PLACEMENT_FAILED"}},
        {"lifecycle": {"state": "FILLED"}},
    ]
    a = _agent_with_journal(entries)
    a._journal_for_persistence()  # call shouldn't mutate
    assert len(a.order_journal) == 2
    assert a.order_journal[0]["lifecycle"]["state"] == "PLACEMENT_FAILED"


def test_journal_for_persistence_caps_at_200():
    entries = [{"lifecycle": {"state": "FILLED"}} for _ in range(250)]
    a = _agent_with_journal(entries)
    out = a._journal_for_persistence()
    assert len(out) == 200


def test_journal_for_persistence_handles_missing_lifecycle():
    """Defensive: legacy entries without lifecycle key should be kept (we only
    filter explicit PLACEMENT_FAILED)."""
    a = _agent_with_journal(
        [
            {"foo": "bar"},  # no lifecycle key — keep
            {"lifecycle": {}},  # no state — keep
            {"lifecycle": {"state": "PLACEMENT_FAILED"}},  # drop
        ]
    )
    out = a._journal_for_persistence()
    assert len(out) == 2


# ── reconciliation ──
# HYDRA Reconciliation Test Suite


# ═══════════════════════════════════════════════════════════════
# Stub helpers
# ═══════════════════════════════════════════════════���═══════════


class _StubRun:
    """Records calls and returns preset response (dict | callable)."""

    def __init__(self, response):
        self._response = response
        self.calls = []
        self._original = None

    def install(self):
        self._original = KrakenCLI._run
        outer = self

        def fake(args, timeout=20):
            outer.calls.append(list(args))
            if callable(outer._response):
                return outer._response(args)
            return outer._response

        KrakenCLI._run = staticmethod(fake)

    def restore(self):
        if self._original is not None:
            KrakenCLI._run = staticmethod(self._original)
            self._original = None


def _make_stream(paper=False) -> ExecutionStream:
    """Create an ExecutionStream with minimal state for reconciliation tests."""
    es = ExecutionStream(paper=paper)
    return es


class _DummyEngine:
    """Placeholder to satisfy engine_ref in known_orders."""

    pass


def _register_order(es, order_id, pair="SOL/USDC", side="BUY", placed_amount=1.0, journal_index=0):
    """Register a known order in the ExecutionStream."""
    userref = int(time.time() * 1000) & 0x7FFFFFFF
    engine = _DummyEngine()
    pre_snap = {"balance": 100.0, "position_size": 0.0}
    es.register(
        order_id=order_id,
        userref=userref,
        journal_index=journal_index,
        pair=pair,
        side=side,
        placed_amount=placed_amount,
        engine_ref=engine,
        pre_trade_snapshot=pre_snap,
    )
    return engine, pre_snap


# All required keys in a terminal event from drain_events / reconcile


# ═══════════════════════════════════════════════════════════════
# TESTS: reconcile_restart_gap
# ═══════════════════════════════════════════════════════════════


class TestReconcileRestartGap:
    def test_paper_mode_returns_empty(self):
        es = _make_stream(paper=True)
        _register_order(es, "TXID1")
        stub = _StubRun({"error": "should not be called"})
        stub.install()
        try:
            events = es.reconcile_restart_gap()
            assert events == []
            assert stub.calls == [], "paper mode should not query API"
        finally:
            stub.restore()

    def test_filled_order(self):
        """Closed order with vol_exec == placed → FILLED."""
        es = _make_stream()
        engine, snap = _register_order(es, "TX_FILL", placed_amount=1.0, journal_index=5)

        resp = {
            "TX_FILL": {
                "status": "closed",
                "vol_exec": "1.0",
                "price": "130.50",
                "fee": "0.065",
                "closetm": "2026-04-12T20:00:00Z",
            }
        }
        stub = _StubRun(resp)
        stub.install()
        try:
            # Patch time.sleep to avoid real delays
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                events = es.reconcile_restart_gap()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        assert len(events) == 1
        ev = events[0]
        assert ev["order_id"] == "TX_FILL"
        assert ev["state"] == "FILLED"
        assert ev["vol_exec"] == 1.0
        assert ev["avg_fill_price"] == 130.50
        assert ev["fee_quote"] == 0.065
        assert ev["journal_index"] == 5
        assert ev["engine_ref"] is engine
        assert ev["pre_trade_snapshot"] is snap
        assert "reconciled" in ev["terminal_reason"]
        assert ev["exec_ids"] == []
        # Order should be removed from _known_orders
        assert "TX_FILL" not in es._known_orders

    def test_cancelled_unfilled(self):
        """Canceled order with vol_exec == 0 → CANCELLED_UNFILLED."""
        es = _make_stream()
        _register_order(es, "TX_CANC", placed_amount=1.0)

        resp = {
            "TX_CANC": {
                "status": "canceled",
                "vol_exec": "0",
                "price": "0",
                "fee": "0",
                "closetm": "...",
            }
        }
        stub = _StubRun(resp)
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                events = es.reconcile_restart_gap()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        assert len(events) == 1
        assert events[0]["state"] == "CANCELLED_UNFILLED"
        assert events[0]["avg_fill_price"] is None

    def test_cancelled_partial(self):
        """Canceled order with vol_exec > 0 → PARTIALLY_FILLED."""
        es = _make_stream()
        _register_order(es, "TX_CP", placed_amount=1.0)

        resp = {
            "TX_CP": {
                "status": "canceled",
                "vol_exec": "0.3",
                "price": "131.00",
                "fee": "0.01",
            }
        }
        stub = _StubRun(resp)
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                events = es.reconcile_restart_gap()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        assert len(events) == 1
        assert events[0]["state"] == "PARTIALLY_FILLED"
        assert events[0]["vol_exec"] == 0.3

    def test_still_open_ignored(self):
        """Open orders should remain in _known_orders, no event emitted."""
        es = _make_stream()
        _register_order(es, "TX_OPEN", placed_amount=1.0)

        resp = {
            "TX_OPEN": {
                "status": "open",
                "vol_exec": "0",
                "price": "0",
                "fee": "0",
            }
        }
        stub = _StubRun(resp)
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                events = es.reconcile_restart_gap()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        assert events == []
        assert "TX_OPEN" in es._known_orders

    def test_unknown_order_id_skipped(self):
        """'unknown' order IDs should not be queried."""
        es = _make_stream()
        # Manually inject an "unknown" entry
        with es._lock:
            es._known_orders["unknown"] = {"placed_amount": 1.0}

        stub = _StubRun({"error": "should not be called"})
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                events = es.reconcile_restart_gap()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        assert events == []
        assert stub.calls == [], "'unknown' IDs should not trigger API calls"

    def test_batching(self):
        """25 orders should produce 2 API calls (batch of 20 + 5)."""
        es = _make_stream()
        for i in range(25):
            _register_order(es, f"TX_{i:03d}", journal_index=i)

        # All orders still "open" — no terminal events
        def query_resp(args):
            result = {}
            for a in args:
                if a.startswith("TX_"):
                    result[a] = {"status": "open", "vol_exec": "0", "price": "0", "fee": "0"}
            return result

        stub = _StubRun(query_resp)
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                events = es.reconcile_restart_gap()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        assert events == []
        # Should have made exactly 2 query-orders calls
        query_calls = [c for c in stub.calls if c[0] == "query-orders"]
        assert len(query_calls) == 2
        # First batch: query-orders + 20 txids + --trades
        assert len(query_calls[0]) == 1 + 20 + 1  # cmd + 20 txids + --trades
        # Second batch: query-orders + 5 txids + --trades
        assert len(query_calls[1]) == 1 + 5 + 1


# ═══════════════════════════════════════════════════════════════
# TESTS: drain_events integration with _pending_reconciliation
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# TESTS: ensure_healthy triggers reconciliation
# ═══════════════════════════════════════════════════════════════


class _FakeProc:
    """Minimal subprocess mock."""

    def __init__(self, rc=None):
        self._rc = rc
        self.terminated = False
        self.stdout = None
        self.stderr = None
        self.pid = 99999

    def poll(self):
        return self._rc

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        pass

    def kill(self):
        pass


class _LiveDaemon(threading.Thread):
    """Mock thread that reports as alive."""

    def __init__(self):
        super().__init__(daemon=True)
        self._started_event = threading.Event()
        self._started_event.set()

    def is_alive(self):
        return True


class TestEnsureHealthyReconciliation:
    def test_ensure_healthy_calls_reconcile_on_restart(self):
        """After a successful restart, reconcile_restart_gap should be called."""
        es = _make_stream()
        # Set up as unhealthy (subprocess exited)
        es._proc = _FakeProc(rc=1)
        es._reader_thread = _LiveDaemon()
        es._last_heartbeat = time.monotonic()

        # Track reconcile calls
        reconcile_calls = []
        original_reconcile = es.reconcile_restart_gap

        def fake_reconcile():
            reconcile_calls.append(True)
            return []

        es.reconcile_restart_gap = fake_reconcile

        # Mock start() to succeed and make the stream healthy
        start_calls = []
        original_start = es.start

        def fake_start():
            start_calls.append(True)
            es._proc = _FakeProc(rc=None)
            es._reader_thread = _LiveDaemon()
            es._last_heartbeat = time.monotonic()
            return True

        es.start = fake_start

        # Mock stop()
        original_stop = es.stop
        es.stop = lambda: None

        try:
            healthy, reason = es.ensure_healthy()
            assert healthy
            assert len(start_calls) == 1, "start() should have been called"
            assert len(reconcile_calls) == 1, "reconcile should have been called after restart"
        finally:
            es.reconcile_restart_gap = original_reconcile
            es.start = original_start
            es.stop = original_stop

    def test_reconcile_events_available_via_drain(self):
        """Events from reconcile after restart should appear in drain_events."""
        es = _make_stream()
        es._proc = _FakeProc(rc=1)
        es._reader_thread = _LiveDaemon()
        es._last_heartbeat = time.monotonic()

        fake_event = {"order_id": "RESTART_TX", "state": "FILLED"}

        def fake_reconcile():
            return [fake_event]

        es.reconcile_restart_gap = fake_reconcile

        def fake_start():
            es._proc = _FakeProc(rc=None)
            es._reader_thread = _LiveDaemon()
            es._last_heartbeat = time.monotonic()
            return True

        es.start = fake_start
        es.stop = lambda: None

        try:
            es.ensure_healthy()
            events = es.drain_events()
            assert len(events) == 1
            assert events[0]["order_id"] == "RESTART_TX"
        finally:
            pass  # no persistent state to restore


# ═══════════════════════════════════════════════════════════════
# RUNNER
# ══════════════════════════════════════════════════════��════════

# ── partial fill reconcile ──
# HYDRA Partial-Fill Reconciliation Test Suite (Fix 3)


# ═══════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════


def _make_engine(balance: float = 1000.0, asset: str = "SOL/USDC") -> HydraEngine:
    e = HydraEngine(initial_balance=balance, asset=asset, sizing=SIZING_COMPETITION)
    # Seed a single "current price" so execute_signal has something to work with
    e.prices = [100.0]
    return e


def _approx(a: float, b: float, tol: float = 1e-6) -> bool:
    return abs(a - b) < tol


# ═══════════════════════════════════════════════════════════════
# Tests
# ═══════════════════════════════════════════════════════════════


class TestPartialFillReconcile:
    """Fix 3: reconcile_partial_fill corrects optimistic commitments."""

    # ---- BUY, no prior position (fresh entry) ----

    def test_buy_full_fill_is_noop(self):
        """vol_exec == placed → no state change."""
        e = _make_engine(balance=1000.0)
        snap = e.snapshot_position()
        # Simulate execute_signal BUY for 2 @ 100: balance -200, position +2
        e.balance = 800.0
        e.position.size = 2.0
        e.position.avg_entry = 100.0
        before = e.snapshot_position()
        e.reconcile_partial_fill(
            side="BUY",
            placed_amount=2.0,
            vol_exec=2.0,
            limit_price=100.0,
            pre_trade_snapshot=snap,
        )
        assert _approx(e.balance, 800.0), f"balance moved: {e.balance}"
        assert _approx(e.position.size, 2.0), f"size moved: {e.position.size}"
        # Nothing changed vs before
        after = e.snapshot_position()
        assert before["balance"] == after["balance"]
        assert before["position_size"] == after["position_size"]

    def test_buy_zero_fill_full_rollback(self):
        """vol_exec == 0 → equivalent to CANCELLED_UNFILLED: restore to snap."""
        e = _make_engine(balance=1000.0)
        snap = e.snapshot_position()
        # Simulate optimistic commit of 2 @ 100
        e.balance = 800.0
        e.position.size = 2.0
        e.position.avg_entry = 100.0
        e.reconcile_partial_fill(
            side="BUY",
            placed_amount=2.0,
            vol_exec=0.0,
            limit_price=100.0,
            pre_trade_snapshot=snap,
        )
        assert _approx(e.balance, 1000.0)
        assert _approx(e.position.size, 0.0)
        assert _approx(e.position.avg_entry, 0.0)

    def test_buy_partial_fill_snapshot_path(self):
        """BUY for 2 @ 100, only 0.5 filled. Engine should hold 0.5 @ 100,
        balance = 1000 - 50 = 950."""
        e = _make_engine(balance=1000.0)
        snap = e.snapshot_position()
        e.balance = 800.0
        e.position.size = 2.0
        e.position.avg_entry = 100.0
        e.reconcile_partial_fill(
            side="BUY",
            placed_amount=2.0,
            vol_exec=0.5,
            limit_price=100.0,
            pre_trade_snapshot=snap,
        )
        assert _approx(e.balance, 950.0), f"balance={e.balance}"
        assert _approx(e.position.size, 0.5), f"size={e.position.size}"
        assert _approx(e.position.avg_entry, 100.0)

    # ---- BUY, average-in (position already existed) ----

    def test_buy_partial_fill_average_in_snapshot_path(self):
        """Pre-existing position 1 @ 90. BUY for 2 @ 100 (optimistic avg becomes
        (90 + 200)/3 ≈ 96.67). Only 0.5 actually fills. Engine should end up
        with 1.5 @ (90 + 50)/1.5 ≈ 93.33."""
        e = _make_engine(balance=1000.0)
        # Seed a prior position
        e.balance = 910.0
        e.position.size = 1.0
        e.position.avg_entry = 90.0
        snap = e.snapshot_position()
        # Optimistic BUY for 2 @ 100
        e.balance = 710.0
        e.position.size = 3.0
        e.position.avg_entry = (90.0 * 1.0 + 100.0 * 2.0) / 3.0
        # vol_exec = 0.5
        e.reconcile_partial_fill(
            side="BUY",
            placed_amount=2.0,
            vol_exec=0.5,
            limit_price=100.0,
            pre_trade_snapshot=snap,
        )
        assert _approx(e.balance, 910.0 - 50.0), f"balance={e.balance}"
        assert _approx(e.position.size, 1.5), f"size={e.position.size}"
        expected_avg = (90.0 * 1.0 + 100.0 * 0.5) / 1.5
        assert _approx(e.position.avg_entry, expected_avg), (
            f"avg_entry={e.position.avg_entry} expected={expected_avg}"
        )

    # ---- BUY, fallback path (no snapshot) ----

    def test_buy_partial_fill_fallback_no_snapshot(self):
        """Arithmetic fallback: refund unfilled × price, reduce size by unfilled.
        avg_entry drift accepted for average-ins — here we use a fresh entry
        so the result is exact."""
        e = _make_engine(balance=1000.0)
        # Simulate post-execute_signal state for a BUY 2 @ 100 that fully
        # optimistically committed (fresh entry)
        e.balance = 800.0
        e.position.size = 2.0
        e.position.avg_entry = 100.0
        e.reconcile_partial_fill(
            side="BUY",
            placed_amount=2.0,
            vol_exec=0.5,
            limit_price=100.0,
            pre_trade_snapshot=None,  # fallback path
        )
        assert _approx(e.balance, 800.0 + 1.5 * 100.0), f"balance={e.balance}"
        assert _approx(e.position.size, 0.5)

    # ---- SELL ----

    def test_sell_full_fill_is_noop(self):
        """SELL for 1 @ 100 fully fills → reconcile does nothing."""
        e = _make_engine(balance=1000.0)
        # Seed a position
        e.balance = 910.0
        e.position.size = 1.0
        e.position.avg_entry = 90.0
        snap = e.snapshot_position()
        # Optimistic SELL for 1 @ 100 — simulated post-commit state
        e.balance = 1010.0
        e.position.size = 0.0
        e.position.avg_entry = 0.0
        before = e.snapshot_position()
        e.reconcile_partial_fill(
            side="SELL",
            placed_amount=1.0,
            vol_exec=1.0,
            limit_price=100.0,
            pre_trade_snapshot=snap,
        )
        after = e.snapshot_position()
        assert before["balance"] == after["balance"]
        assert before["position_size"] == after["position_size"]

    def test_sell_zero_fill_full_rollback(self):
        """SELL for 1 @ 100 with vol_exec=0 → restore fully to snapshot."""
        e = _make_engine(balance=1000.0)
        e.balance = 910.0
        e.position.size = 1.0
        e.position.avg_entry = 90.0
        snap = e.snapshot_position()
        # Optimistic SELL commit
        e.balance = 1010.0
        e.position.size = 0.0
        e.position.avg_entry = 0.0
        e.reconcile_partial_fill(
            side="SELL",
            placed_amount=1.0,
            vol_exec=0.0,
            limit_price=100.0,
            pre_trade_snapshot=snap,
        )
        assert _approx(e.balance, 910.0)
        assert _approx(e.position.size, 1.0)
        assert _approx(e.position.avg_entry, 90.0)

    def test_sell_partial_fill_snapshot_path(self):
        """Position 2 @ 90. SELL for 2 @ 100 (full close optimistic). Only 0.5
        fills. Engine should end up holding 1.5 @ 90, balance = 910+50=960."""
        e = _make_engine(balance=1000.0)
        e.balance = 820.0
        e.position.size = 2.0
        e.position.avg_entry = 90.0
        snap = e.snapshot_position()
        # Optimistic SELL for 2 @ 100 (profit (100-90)*2 = 20, revenue 200)
        e.balance = 1020.0
        e.position.size = 0.0
        e.position.avg_entry = 0.0
        e.position.realized_pnl = 20.0
        e.reconcile_partial_fill(
            side="SELL",
            placed_amount=2.0,
            vol_exec=0.5,
            limit_price=100.0,
            pre_trade_snapshot=snap,
        )
        # Expected: restored to snap (2 @ 90, balance 820), then SELL of 0.5
        # applied: revenue 50, profit 5, size → 1.5.
        assert _approx(e.balance, 820.0 + 50.0), f"balance={e.balance}"
        assert _approx(e.position.size, 1.5), f"size={e.position.size}"
        assert _approx(e.position.avg_entry, 90.0)
        # Realized pnl accumulates for partial closes (cleared only on full close)
        assert _approx(e.position.realized_pnl, 5.0)

    def test_sell_partial_fill_fallback_no_snapshot(self):
        """SELL for 2 @ 100 optimistically committed. vol_exec=0.5 with no
        snapshot. Arithmetic fallback undoes 1.5 worth of the SELL: balance
        -= 150, position += 1.5."""
        e = _make_engine(balance=1000.0)
        # Simulate post-commit: was 2 @ 90, SELL 2 @ 100 fully committed
        e.balance = 1020.0
        e.position.size = 0.0
        e.position.avg_entry = 0.0
        e.reconcile_partial_fill(
            side="SELL",
            placed_amount=2.0,
            vol_exec=0.5,
            limit_price=100.0,
            pre_trade_snapshot=None,
        )
        assert _approx(e.balance, 1020.0 - 150.0)
        assert _approx(e.position.size, 1.5)

    # ---- Degenerate / defensive ----

    def test_placed_zero_is_noop(self):
        e = _make_engine(balance=1000.0)
        before = e.snapshot_position()
        e.reconcile_partial_fill(
            side="BUY",
            placed_amount=0.0,
            vol_exec=0.0,
            limit_price=100.0,
            pre_trade_snapshot=before,
        )
        after = e.snapshot_position()
        assert before == after

    def test_negative_vol_exec_treated_as_zero(self):
        """Defensive: malformed event with vol_exec<0 → treat as zero-fill."""
        e = _make_engine(balance=1000.0)
        snap = e.snapshot_position()
        # Optimistic commit
        e.balance = 800.0
        e.position.size = 2.0
        e.position.avg_entry = 100.0
        e.reconcile_partial_fill(
            side="BUY",
            placed_amount=2.0,
            vol_exec=-0.5,
            limit_price=100.0,
            pre_trade_snapshot=snap,
        )
        assert _approx(e.balance, 1000.0)
        assert _approx(e.position.size, 0.0)


# ═══════════════════════════════════════════════════════════════
# RUNNER
# ═══════════════════════════════════════════════════════════════

# ── resume reconcile ──
# HYDRA Resume Reconciliation Test Suite


# ═══════════════════════════════════════════════════════════════
# Stub helpers
# ═══════════════════════════════════════════════════════════════


class _StubRun_resume_reconcile:
    def __init__(self, response):
        self._response = response
        self.calls = []
        self._original = None

    def install(self):
        self._original = KrakenCLI._run
        outer = self

        def fake(args, timeout=20):
            outer.calls.append(list(args))
            if callable(outer._response):
                return outer._response(args)
            return outer._response

        KrakenCLI._run = staticmethod(fake)

    def restore(self):
        if self._original is not None:
            KrakenCLI._run = staticmethod(self._original)
            self._original = None


def _make_agent(journal=None, pairs=None):
    """Minimal HydraAgent with just enough state for _reconcile_stale_placed."""
    agent = object.__new__(HydraAgent)
    agent.paper = False
    agent.pairs = pairs or ["SOL/USDC"]
    agent.order_journal = journal if journal is not None else []
    agent.execution_stream = FakeExecutionStream()
    agent.execution_stream.start()
    # Create minimal engines
    agent.engines = {}
    for pair in agent.pairs:
        engine = object.__new__(HydraEngine)
        engine.prices = [100.0]
        agent.engines[pair] = engine
    return agent


def _make_placed_entry(pair="SOL/USDC", side="BUY", order_id="TX_ABC", userref=12345, amount=1.0):
    """Create a minimal PLACED journal entry."""
    return {
        "placed_at": "2026-04-12T20:00:00Z",
        "pair": pair,
        "side": side,
        "intent": {
            "amount": amount,
            "limit_price": 130.0,
            "post_only": True,
            "order_type": "limit",
            "paper": False,
        },
        "decision": {
            "strategy": "MOMENTUM",
            "regime": "TREND_UP",
            "reason": "test",
            "confidence": 0.75,
        },
        "order_ref": {
            "order_userref": userref,
            "order_id": order_id,
        },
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


def _make_filled_entry(pair="SOL/USDC", side="BUY", order_id="TX_DONE"):
    """Create a journal entry already in FILLED state."""
    entry = _make_placed_entry(pair=pair, side=side, order_id=order_id)
    entry["lifecycle"]["state"] = "FILLED"
    entry["lifecycle"]["vol_exec"] = 1.0
    entry["lifecycle"]["avg_fill_price"] = 130.0
    entry["lifecycle"]["final_at"] = "2026-04-12T20:05:00Z"
    return entry


# ═══════════════════════════════════════════════════════════════
# TESTS
# ═══════════════════════════════════════════════════════════════


class TestReconcileStalePlaced:
    def test_no_placed_entries_noop(self):
        """Journal with no PLACED entries → no API calls."""
        journal = [_make_filled_entry()]
        agent = _make_agent(journal=journal)
        stub = _StubRun_resume_reconcile({"error": "should not be called"})
        stub.install()
        try:
            agent._reconcile_stale_placed()
            assert stub.calls == [], "no API calls when no PLACED entries"
        finally:
            stub.restore()

    def test_placed_filled_updates_journal(self):
        """PLACED + exchange fill trues avg_entry to the exchange price.

        The optimistic book is the candle close. The journal carries
        snapshot_position() from before that book, and the exchange price
        is different. true_up_fill must win.
        """
        candle_close = 100.0
        exchange_px = 130.50
        eng = HydraEngine(initial_balance=5000.0, asset="SOL/USDC")
        eng.ingest_candle(
            {
                "open": candle_close,
                "high": candle_close + 0.5,
                "low": candle_close - 0.5,
                "close": candle_close,
                "volume": 10.0,
                "timestamp": 1_700_000_000.0,
            }
        )
        assert eng.prices[-1] == candle_close
        snap = eng.snapshot_position()
        # Optimistic fill at the candle close, not the exchange price.
        eng.position.size = 1.0
        eng.position.avg_entry = candle_close
        eng.balance -= candle_close

        entry = _make_placed_entry(order_id="TX_FILL", amount=1.0)
        entry["intent"]["limit_price"] = candle_close
        entry["pre_trade_snapshot"] = snap
        agent = _make_agent(journal=[entry])
        agent.engines["SOL/USDC"] = eng

        resp = {
            "TX_FILL": {
                "status": "closed",
                "vol_exec": "1.0",
                "price": str(exchange_px),
                "fee": "0.065",
                "closetm": "2026-04-12T20:10:00Z",
            }
        }
        stub = _StubRun_resume_reconcile(resp)
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                agent._reconcile_stale_placed()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        lc = entry["lifecycle"]
        assert lc["state"] == "FILLED"
        assert lc["vol_exec"] == 1.0
        assert lc["avg_fill_price"] == exchange_px
        assert lc["fee_quote"] == 0.065
        assert "reconciled on resume" in lc["terminal_reason"]
        assert eng.position.avg_entry == exchange_px
        assert eng.position.avg_entry != candle_close

    def test_placed_partially_filled_closed(self):
        """PLACED + exchange closed with partial fill → PARTIALLY_FILLED."""
        entry = _make_placed_entry(order_id="TX_PART", amount=2.0)
        agent = _make_agent(journal=[entry])

        resp = {
            "TX_PART": {
                "status": "closed",
                "vol_exec": "0.5",
                "price": "130.00",
                "fee": "0.03",
            }
        }
        stub = _StubRun_resume_reconcile(resp)
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                agent._reconcile_stale_placed()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        assert entry["lifecycle"]["state"] == "PARTIALLY_FILLED"
        assert entry["lifecycle"]["vol_exec"] == 0.5

    def test_placed_unknown_order_id_skipped(self):
        """PLACED with order_id='unknown' → skipped, no API call."""
        entry = _make_placed_entry(order_id="unknown")
        agent = _make_agent(journal=[entry])

        stub = _StubRun_resume_reconcile({"error": "should not be called"})
        stub.install()
        try:
            agent._reconcile_stale_placed()
            assert stub.calls == []
        finally:
            stub.restore()

    def test_api_error_graceful(self):
        """Query error → entries left as PLACED, no crash."""
        entry = _make_placed_entry(order_id="TX_ERR")
        agent = _make_agent(journal=[entry])

        stub = _StubRun_resume_reconcile({"error": "EAPI:Rate limit"})
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                agent._reconcile_stale_placed()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        # Entry should remain PLACED
        assert entry["lifecycle"]["state"] == "PLACED"

    def test_batching(self):
        """25 PLACED entries → 2 batch API calls."""
        entries = [_make_placed_entry(order_id=f"TX_{i:03d}", userref=i) for i in range(25)]
        agent = _make_agent(journal=entries)

        def query_resp(args):
            result = {}
            for a in args:
                if a.startswith("TX_"):
                    result[a] = {"status": "open", "vol_exec": "0", "price": "0", "fee": "0"}
            return result

        stub = _StubRun_resume_reconcile(query_resp)
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                agent._reconcile_stale_placed()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        query_calls = [c for c in stub.calls if c[0] == "query-orders"]
        assert len(query_calls) == 2
        # First batch: 20 txids + --trades
        assert len(query_calls[0]) == 1 + 20 + 1
        # Second batch: 5 txids + --trades
        assert len(query_calls[1]) == 1 + 5 + 1

    def test_mixed_outcomes(self):
        """Multiple entries with different exchange statuses handled correctly."""
        e_filled = _make_placed_entry(order_id="TX_F", amount=1.0)
        e_canc = _make_placed_entry(order_id="TX_C", amount=1.0)
        e_open = _make_placed_entry(order_id="TX_O", amount=1.0, userref=77777)
        agent = _make_agent(journal=[e_filled, e_canc, e_open])

        resp = {
            "TX_F": {"status": "closed", "vol_exec": "1.0", "price": "130.0", "fee": "0.05"},
            "TX_C": {"status": "canceled", "vol_exec": "0", "price": "0", "fee": "0"},
            "TX_O": {"status": "open", "vol_exec": "0", "price": "0", "fee": "0"},
        }
        stub = _StubRun_resume_reconcile(resp)
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                agent._reconcile_stale_placed()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        assert e_filled["lifecycle"]["state"] == "FILLED"
        assert e_canc["lifecycle"]["state"] == "CANCELLED_UNFILLED"
        assert e_open["lifecycle"]["state"] == "PLACED"  # still open
        assert "TX_O" in agent.execution_stream._known_orders

    def test_duplicate_order_ids_deduped(self):
        """Same order_id in two entries → only one API query."""
        e1 = _make_placed_entry(order_id="TX_DUP")
        e2 = _make_placed_entry(order_id="TX_DUP")
        agent = _make_agent(journal=[e1, e2])

        resp = {
            "TX_DUP": {
                "status": "closed",
                "vol_exec": "1.0",
                "price": "130.0",
                "fee": "0.05",
            }
        }
        stub = _StubRun_resume_reconcile(resp)
        stub.install()
        try:
            orig_sleep = time.sleep
            time.sleep = lambda *a, **kw: None
            try:
                agent._reconcile_stale_placed()
            finally:
                time.sleep = orig_sleep
        finally:
            stub.restore()

        query_calls = [c for c in stub.calls if c[0] == "query-orders"]
        assert len(query_calls) == 1
        # Only one TX_DUP in the args (not two)
        assert query_calls[0].count("TX_DUP") == 1


# ═══════════════════════════════════════════════════════════════
# Userref counter persistence (Fix 2 — restart collision prevention)
# ═══════════════════════════════════════════════════════════════


class TestUserrefPersistence:
    """Fix 2: _userref_counter must never re-issue a value still in the
    journal/exchange after a restart. The current-time seed in __init__ is
    only a floor; _reseed_userref_from_history raises it above anything
    historically used, and _save_snapshot persists it so --resume inherits.
    """

    def _bare_agent(self, journal=None):
        """Construct a minimal agent with only the fields we need for the
        userref helpers. Bypasses the full __init__."""
        agent = object.__new__(HydraAgent)
        agent.order_journal = journal if journal is not None else []
        agent._userref_counter = 100  # low baseline
        return agent

    def test_journal_max_userref_scans_entries(self):
        journal = [
            {"order_ref": {"order_userref": 500, "order_id": "A"}},
            {"order_ref": {"order_userref": 1200, "order_id": "B"}},
            {"order_ref": {"order_userref": 800, "order_id": "C"}},
            # Non-int and malformed entries should be ignored, not raise
            {"order_ref": {"order_userref": None}},
            {"order_ref": None},
            {},
            "not a dict",
        ]
        agent = self._bare_agent(journal)
        assert agent._journal_max_userref() == 1200

    def test_reseed_raises_counter_above_journal_max(self):
        journal = [{"order_ref": {"order_userref": 99999, "order_id": "A"}}]
        agent = self._bare_agent(journal)
        agent._userref_counter = 50000  # below journal_max
        agent._reseed_userref_from_history()
        # Must be > 99999 + safety gap
        assert agent._userref_counter >= 99999 + HydraAgent._USERREF_SAFETY_GAP

    def test_reseed_does_not_lower_counter(self):
        journal = [{"order_ref": {"order_userref": 100, "order_id": "A"}}]
        agent = self._bare_agent(journal)
        agent._userref_counter = 500_000  # already far above
        agent._reseed_userref_from_history()
        # Must not decrease
        assert agent._userref_counter == 500_000

    def test_next_userref_monotonic(self):
        agent = self._bare_agent([])
        agent._userref_counter = 100
        a = agent._next_userref()
        b = agent._next_userref()
        c = agent._next_userref()
        assert a < b < c
        assert b == a + 1
        assert c == a + 2

    def test_next_userref_wrap_consults_journal(self):
        # Near the int32 ceiling; wrap should reseed above journal_max, not
        # blindly reset to a time-seed that could collide with old entries.
        journal = [{"order_ref": {"order_userref": 1_000_000, "order_id": "A"}}]
        agent = self._bare_agent(journal)
        agent._userref_counter = 0x7FFFFFFF  # next += 1 triggers wrap
        new = agent._next_userref()
        # Reseed should be at least max(time_seed, 1_000_000 + safety_gap)
        assert new >= 1_000_000 + HydraAgent._USERREF_SAFETY_GAP
        assert new <= 0x7FFFFFFF

    def test_snapshot_round_trip_persists_counter(self):
        """_save_snapshot writes userref_counter; _load_snapshot reads it and
        raises (never lowers) _userref_counter."""
        import json as _json
        import tempfile

        from hydra_agent import CrossPairCoordinator

        # Build a reasonably complete agent for the save/load path.
        agent = object.__new__(HydraAgent)
        agent.mode = "competition"
        agent.paper = True
        agent.pairs = ["SOL/USDC"]
        agent._competition_start_balance = 100.0
        agent.engines = {}
        agent.coordinator = CrossPairCoordinator(["SOL/USDC"])
        agent.order_journal = []
        agent._userref_counter = 777_777

        with tempfile.TemporaryDirectory() as tmp:
            agent._snapshot_dir = tmp
            agent._save_snapshot()

            # Verify the file actually persisted it
            snap_path = agent._snapshot_path()
            with open(snap_path) as f:
                on_disk = _json.load(f)
            assert on_disk["userref_counter"] == 777_777

            # Fresh agent, low initial counter, loads from disk.
            agent2 = object.__new__(HydraAgent)
            agent2.mode = "competition"
            agent2.paper = True
            agent2.pairs = ["SOL/USDC"]
            agent2._competition_start_balance = None
            agent2.engines = {}
            agent2.coordinator = CrossPairCoordinator(["SOL/USDC"])
            agent2.order_journal = []
            agent2._snapshot_dir = tmp
            agent2._userref_counter = 100  # below persisted
            agent2._load_snapshot()
            assert agent2._userref_counter >= 777_777

            # And if the in-memory floor was already higher, load must NOT
            # lower it.
            agent3 = object.__new__(HydraAgent)
            agent3.mode = "competition"
            agent3.paper = True
            agent3.pairs = ["SOL/USDC"]
            agent3._competition_start_balance = None
            agent3.engines = {}
            agent3.coordinator = CrossPairCoordinator(["SOL/USDC"])
            agent3.order_journal = []
            agent3._snapshot_dir = tmp
            agent3._userref_counter = 2_000_000  # already higher
            agent3._load_snapshot()
            assert agent3._userref_counter == 2_000_000


# ═══════════════════════════════════════════════════════════════
# RUNNER
# ═══════════════════════════════════════════════════════════════

# ── resume seed order ──
# Resume must reconcile stale working orders BEFORE seeding balances.


PAIRS = ["BTC/USD", "ETH/USD", "ZEC/USD"]
PRICES = {"BTC/USD": 60000.0, "ETH/USD": 3000.0, "ZEC/USD": 40.0}


def _engine(pair, balance):
    eng = HydraEngine(initial_balance=balance, asset=pair, candle_interval=60)
    for i in range(60):
        px = PRICES[pair]
        eng.ingest_candle(
            {
                "open": px,
                "high": px * 1.001,
                "low": px * 0.999,
                "close": px,
                "volume": 1.0,
                "timestamp": 1_700_000_000.0 + 3600 * i,
            }
        )
    return eng


def _agent_with_resting_buy():
    agent = object.__new__(HydraAgent)
    agent.pairs = list(PAIRS)
    agent.paper = False
    agent.demo = False
    agent.triangle = None
    agent.order_journal = []
    agent._books_dirty = False
    agent._cancel_sent_ids = set()
    agent.engines = {p: _engine(p, 300.0) for p in PAIRS}
    agent.coordinator = CrossPairCoordinator(list(PAIRS))
    agent.execution_stream = ExecutionStream(paper=False)
    agent.balance_stream = None
    agent._cached_balance = {"USD": 900.0}
    agent._cached_free_balance = {"USD": 900.0}
    agent.initial_balance = 900.0
    agent._constructor_balance_split = 300.0
    btc = agent.engines["BTC/USD"]
    pre = btc.snapshot_position()
    btc._apply_buy_fill(0.0045, 60000.0, "optimistic", Strategy.MOMENTUM, 0.8)
    agent.order_journal.append(
        {
            "placed_at": "2026-09-30T23:59:00+00:00",
            "pair": "BTC/USD",
            "side": "BUY",
            "intent": {"amount": 0.0045, "limit_price": 60000.0, "paper": False},
            "order_ref": {"order_userref": 3, "order_id": "OBUY"},
            "pre_trade_snapshot": pre,
            "lifecycle": {"state": "PLACED", "vol_exec": 0.0, "fee_quote": 0.0, "exec_ids": []},
        }
    )
    return agent


def test_reconcile_then_seed_matches_the_exchange_pool():
    agent = _agent_with_resting_buy()
    cancelled = {"OBUY": {"status": "canceled", "vol_exec": "0", "price": "0", "fee": "0"}}
    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "query_orders", return_value=cancelled),
        mock.patch.object(HydraAgent, "_get_asset_prices", return_value={}),
    ):
        agent._reconcile_stale_placed()
        agent._set_engine_balances(per_pair_usd=300.0)
    cash = {p: e.balance for p, e in agent.engines.items()}
    assert abs(sum(cash.values()) - 900.0) < 1e-6, cash
    assert all(e.position.size == 0.0 for e in agent.engines.values())


def test_run_reconciles_before_seeding_balances():
    class _StopAfterSeed(Exception):
        pass

    agent = _agent_with_resting_buy()
    agent.interval = 60
    agent.candle_interval = 60
    agent.broadcaster = SimpleNamespace(start=lambda: None)
    agent._print_banner = lambda: None
    agent._remember_account_balance = lambda _bal: None
    agent._compute_balance_usd = lambda _bal: {
        "tradable_usd": 900.0,
        "staked_usd": 0.0,
        "total_usd": 900.0,
    }

    call_order = []
    agent._reconcile_stale_placed = lambda: call_order.append("reconcile")

    def _record_seed(_per_pair_usd):
        call_order.append("seed")
        raise _StopAfterSeed()

    agent._set_engine_balances = _record_seed

    with (
        mock.patch("hydra_agent.time.sleep"),
        mock.patch.object(KrakenCLI, "cancel_after", return_value={}),
        mock.patch.object(KrakenCLI, "load_pair_constants", return_value={}),
        mock.patch.object(KrakenCLI, "ohlc", return_value=[]),
        mock.patch.object(KrakenCLI, "balance", return_value={"USD": 900.0}),
        mock.patch.object(KrakenCLI, "free_balance", return_value={"USD": 900.0}),
    ):
        try:
            agent.run()
        except _StopAfterSeed:
            pass

    assert call_order == ["reconcile", "seed"]


class TestDrainEventsReconciliation:
    def test_drain_clears_buffer(self):
        """After draining, _pending_reconciliation should be empty."""
        es = _make_stream()
        es._pending_reconciliation.append({"order_id": "X"})
        es._pending_reconciliation.append({"order_id": "Y"})
        events = es.drain_events()
        assert len(events) == 2
        assert es._pending_reconciliation == []
