"""Streams."""

from __future__ import annotations

import sys
import threading
import time
from unittest import mock

from hydra_agent import HydraAgent
from hydra_engine import HydraEngine, OrderBookAnalyzer
from hydra_kraken_cli import KrakenCLI
from hydra_streams import (
    BalanceStream,
    BookStream,
    CandleStream,
    ExecutionStream,
    FakeExecutionStream,
    TickerStream,
    _is_kraken_cli_ack_noise,
    candle_open_epoch,
)

# ── execution stream ──
# HYDRA ExecutionStream Health & Auto-Restart Test Suite


# ═══════════════════════════════════════════════════════════════
# Helpers — fake Popen object so we don't actually spawn anything
# ═══════════════════════════════════════════════════════════════


class _FakeProc:
    """Stand-in for subprocess.Popen with controllable poll() behavior."""

    def __init__(self, rc=None):
        self._rc = rc
        self.terminated = False
        self.killed = False
        self.stdout = None
        self.stderr = None
        self.pid = 99999

    def poll(self):
        return self._rc

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True
        if self._rc is None:
            self._rc = -9

    def wait(self, timeout=None):
        return self._rc

    def set_exit(self, rc):
        self._rc = rc


def _make_stream_with_fake_proc(rc=None, hb_age_s=0.0, reader_alive=True):
    """Build an ExecutionStream wired to a _FakeProc, with the heartbeat and
    reader-thread state preconfigured to whatever the test needs."""
    es = ExecutionStream(paper=False)
    es.READER_JOIN_TIMEOUT_S = 0.01  # the fake reader never exits by itself
    es._proc = _FakeProc(rc=rc)
    # Heartbeat tracked on the monotonic clock — match production semantics
    # so the staleness math is identical.
    es._last_heartbeat = time.monotonic() - hb_age_s
    if reader_alive:
        # A trivially-alive thread we can interrogate via .is_alive()
        es._reader_thread = _LiveDaemon()
    else:
        es._reader_thread = _DeadThread()
    return es


class _LiveDaemon(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, target=self._run)
        self._stop = threading.Event()
        self.start()

    def _run(self):
        self._stop.wait()  # block until told to stop

    def stop(self):
        self._stop.set()


class _DeadThread:
    """Quack-alike for a thread that has already exited."""

    def is_alive(self):
        return False

    def join(self, timeout=None):
        pass


# ═══════════════════════════════════════════════════════════════
# TEST: health_status — paper short-circuit
# ═══════════════════════════════════════════════════════════════


class TestHealthStatusPaper:
    def test_paper_ensure_healthy_noop(self):
        es = ExecutionStream(paper=True)
        # Even with no proc, paper short-circuits.
        assert es.ensure_healthy() == (True, "")


# ═══════════════════════════════════════════════════════════════
# TEST: health_status — diagnostic reasons
# ═══════════════════════════════════════════════════════════════


class TestHealthStatusReasons:
    def test_reader_thread_dead_unknown_reason(self):
        es = _make_stream_with_fake_proc(rc=None, reader_alive=False)
        es._reader_exit_reason = None
        ok, reason = es.health_status()
        assert ok is False
        assert "unknown" in reason

    def test_heartbeat_stale_includes_age(self):
        # Public streams still require a stdout heartbeat (ticker/ohlc
        # traffic). Private streams do not — see test_exec_quiet_*.
        from hydra_streams import TickerStream

        ts = TickerStream(["BTC/USD"], paper=False)
        ts._proc = _FakeProc(rc=None)
        ts._last_heartbeat = time.monotonic() - 60.0
        ts._reader_thread = _LiveDaemon()
        try:
            ok, reason = ts.health_status()
            assert ok is False
            assert "no heartbeat" in reason
            assert "60s" in reason
        finally:
            ts._reader_thread.stop()

    def test_exec_quiet_after_snapshot_is_healthy(self):
        """kraken-cli 0.4.1 swallows Event::Heartbeat at the JSON sink
        (stdout is command data only). After snap-orders, a quiet
        executions socket is not a dead stream — restarting it every
        300s tick dropped fills."""
        es = _make_stream_with_fake_proc(rc=None, hb_age_s=60.0)
        es._got_data = True
        try:
            assert es.health_status() == (True, "")
        finally:
            es._reader_thread.stop()

    def test_exec_snapshot_message_marks_got_data(self):
        """Health after a real executions snapshot frame — not a poked flag."""
        es = _make_stream_with_fake_proc(rc=None, hb_age_s=60.0)
        es._got_data = False
        es._started_at = time.monotonic() - 60.0
        try:
            ok, reason = es.health_status()
            assert ok is False
            assert "no data" in reason
            es._on_message(
                {
                    "channel": "executions",
                    "type": "snapshot",
                    "data": [],
                    "sequence": 1,
                }
            )
            assert es.health_status() == (True, "")
        finally:
            es._reader_thread.stop()


# ═══════════════════════════════════════════════════════════════
# TEST: ensure_healthy — auto-restart and cooldown
# ═══════════════════════════════════════════════════════════════


class _RestartCounter:
    """Replaces ExecutionStream.start so tests can track invocations without
    spawning a real subprocess."""

    def __init__(self, es: ExecutionStream, restart_makes_healthy=True):
        self.es = es
        self.calls = 0
        self.restart_makes_healthy = restart_makes_healthy
        self._original = es.start

    def install(self):
        def fake_start():
            self.calls += 1
            if self.restart_makes_healthy:
                self.es._proc = _FakeProc(rc=None)
                self.es._reader_thread = _LiveDaemon()
                self.es._last_heartbeat = time.monotonic()
            return True

        self.es.start = fake_start

    def restore(self):
        self.es.start = self._original


class TestEnsureHealthyRestart:
    def test_healthy_returns_without_restart(self):
        es = _make_stream_with_fake_proc(rc=None, hb_age_s=1.0)
        rc = _RestartCounter(es)
        rc.install()
        try:
            ok, reason = es.ensure_healthy()
            assert ok is True
            assert reason == ""
            assert rc.calls == 0
        finally:
            rc.restore()
            es._reader_thread.stop()

    def test_cooldown_suppresses_second_restart(self):
        es = _make_stream_with_fake_proc(rc=137)
        es._last_restart_attempt = time.monotonic() - es.RESTART_COOLDOWN_S - 1
        rc = _RestartCounter(es, restart_makes_healthy=False)
        rc.install()
        try:
            es.ensure_healthy()
            # First call attempted a restart
            assert rc.calls == 1
            # Mark unhealthy again — second call must NOT call start() because
            # the cooldown timer was just bumped.
            es._proc = _FakeProc(rc=137)
            ok, reason = es.ensure_healthy()
            assert rc.calls == 1, "second call should be cooldown-suppressed"
            assert ok is False
        finally:
            rc.restore()
            if es._reader_thread is not None:
                try:
                    es._reader_thread.stop()
                except Exception:
                    pass


# ═══════════════════════════════════════════════════════════════
# TEST: heartbeat dispatch updates the timestamp
# ═══════════════════════════════════════════════════════════════


class TestDispatchHeartbeat:
    def test_heartbeat_channel_bumps_timestamp(self):
        es = ExecutionStream(paper=False)
        es._last_heartbeat = 0.0  # ancient
        es._on_message({"channel": "heartbeat"})
        # Production uses monotonic; the bump must be a recent monotonic value.
        assert es._last_heartbeat > time.monotonic() - 1.0

    def test_status_channel_does_not_bump(self):
        es = ExecutionStream(paper=False)
        es._last_heartbeat = 12345.0  # canary value
        es._on_message({"channel": "status", "data": []})
        assert es._last_heartbeat == 12345.0

    def test_subscribe_response_does_not_bump(self):
        es = ExecutionStream(paper=False)
        es._last_heartbeat = 12345.0
        es._on_message({"method": "subscribe", "success": True})
        assert es._last_heartbeat == 12345.0


# ═══════════════════════════════════════════════════════════════
# TEST: FakeExecutionStream parity — health_status / ensure_healthy
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# TEST: restart preserves correlation maps + resets sequence
# ═══════════════════════════════════════════════════════════════


class TestRestartStatePreservation:
    def test_restart_preserves_known_orders(self):
        """An auto-restart in the middle of a placed-but-unfilled order must
        NOT lose the correlation map — the new subprocess's snapshot replay
        will deliver the fill via the same order_id, and the agent needs
        the journal_index + engine_ref + pre_trade_snapshot to finalize."""
        es = _make_stream_with_fake_proc(rc=137)
        # Pre-register an in-flight order
        es.register(
            order_id="ORDER_ABC",
            userref=12345,
            journal_index=7,
            pair="SOL/USDC",
            side="BUY",
            placed_amount=1.0,
            engine_ref="<engine>",
            pre_trade_snapshot={"size": 0},
        )
        es.reconcile_restart_gap = lambda: []  # asks Kraken; tested elsewhere
        es._last_restart_attempt = time.monotonic() - es.RESTART_COOLDOWN_S - 1
        rc = _RestartCounter(es)
        rc.install()
        try:
            es.ensure_healthy()
            assert rc.calls == 1, "restart must actually run for this test to mean anything"
            assert "ORDER_ABC" in es._known_orders
            assert es._userref_to_order_id.get(12345) == "ORDER_ABC"
            entry = es._known_orders["ORDER_ABC"]
            assert entry["journal_index"] == 7
            assert entry["pair"] == "SOL/USDC"
            assert entry["pre_trade_snapshot"] == {"size": 0}
        finally:
            rc.restore()
            if es._reader_thread is not None:
                try:
                    es._reader_thread.stop()
                except Exception:
                    pass

    def test_start_resets_last_sequence(self):
        """A restart spawns a fresh WS connection that starts its own
        sequence numbering at 1. Carrying over the old _last_sequence would
        produce a spurious 'sequence gap' warning on the first executions
        message after restart."""
        import hydra_streams

        es = ExecutionStream(paper=False)
        es._last_sequence = 9999
        # Patch the subprocess module reference used inside hydra_streams so
        # start() spawns a stub instead of a real wsl.exe. Restore in finally
        # to keep sibling tests hermetic.
        original_popen = hydra_streams.subprocess.Popen
        try:
            hydra_streams.subprocess.Popen = lambda *a, **kw: _make_empty_fake_proc()
            # Suppress the [EXECSTREAM] start/exit prints so they don't
            # pollute test output — they're normal here, just noisy.
            with _PrintCapture():
                ok = es.start()
                # Give the reader thread a moment to drain its empty iterator
                # and exit cleanly so its 'reader thread exited' print also
                # falls inside the capture window.
                if es._reader_thread is not None:
                    es._reader_thread.join(timeout=1.0)
            assert ok is True
            assert es._last_sequence is None
        finally:
            hydra_streams.subprocess.Popen = original_popen
            with _PrintCapture():
                es.stop()


def _make_empty_fake_proc():
    """A _FakeProc whose stdout/stderr are immediately-exhausted iterators
    so start()'s reader/stderr threads exit cleanly without blocking."""
    proc = _FakeProc(rc=None)
    proc.stdout = _EmptyIter()
    proc.stderr = _EmptyIter()
    return proc


class _EmptyIter:
    """Behaves like an immediately-exhausted file iterator (iter() then EOF)."""

    def __iter__(self):
        return iter([])


# ═══════════════════════════════════════════════════════════════
# TEST: agent tick warning rate-limit (transition only)
# ═══════════════════════════════════════════════════════════════


class _PrintCapture:
    """Captures stdout prints emitted during a block."""

    def __init__(self):
        self.lines = []

    def __enter__(self):
        import io

        self._buf = io.StringIO()
        self._sys_stdout = sys.stdout
        sys.stdout = self._buf
        return self

    def __exit__(self, *exc):
        sys.stdout = self._sys_stdout
        self.lines = self._buf.getvalue().splitlines()


def _make_agent_with_stream(stream):
    """Minimal HydraAgent instance wired to test _check_execution_stream_health()."""
    from hydra_agent import HydraAgent

    agent = object.__new__(HydraAgent)
    agent.execution_stream = stream
    agent._exec_stream_warned_reason = None
    return agent


class TestAgentTickWarningRateLimit:
    def test_recovery_prints_healthy_again_once(self):
        stream = FakeExecutionStream()
        stream.set_healthy(False)
        agent = _make_agent_with_stream(stream)
        with _PrintCapture():
            agent._check_execution_stream_health()
        stream.set_healthy(True)
        with _PrintCapture() as cap:
            agent._check_execution_stream_health()
        recovery_lines = [l for l in cap.lines if "healthy again" in l]
        assert len(recovery_lines) == 1
        assert agent._exec_stream_warned_reason is None
        with _PrintCapture() as cap:
            agent._check_execution_stream_health()
            agent._check_execution_stream_health()
        assert all("healthy again" not in l for l in cap.lines)

    def test_paper_stream_skips_check_entirely(self):
        stream = ExecutionStream(paper=True)
        agent = _make_agent_with_stream(stream)
        with _PrintCapture() as cap:
            agent._check_execution_stream_health()
        assert cap.lines == []
        assert agent._exec_stream_warned_reason is None


# ═══════════════════════════════════════════════════════════════
# Test runner
# ═══════════════════════════════════════════════════════════════


class TestFillTolerance:
    """_is_fully_filled tolerance (audit-2026-05-28 finding #5).

    The previous 1% tolerance mis-classified near-full fills (e.g. 99.5% of
    placed) as FILLED, skipping reconcile_partial_fill and leaving the engine
    permanently over-committed. The dust-level FILL_TOLERANCE (1e-6) absorbs
    float noise on genuine full fills while routing any real shortfall to the
    PARTIALLY_FILLED path.
    """

    def test_near_full_fill_is_partial(self):
        from hydra_streams import _is_fully_filled

        # 99.5% filled must NOT be treated as fully filled (the bug case).
        assert _is_fully_filled(0.995, 1.0) is False
        assert _is_fully_filled(99.5, 100.0) is False

    def test_zero_placed_is_not_filled(self):
        from hydra_streams import _is_fully_filled

        assert _is_fully_filled(0.0, 0.0) is False


# ── candle stream ──
# HYDRA CandleStream Test Suite


PAIRS = ["SOL/USDC", "SOL/BTC", "BTC/USDC"]


def _make_stream(paper=False):
    return CandleStream(pairs=PAIRS, interval=5, paper=paper)


class TestCandleStreamDispatch:
    def test_heartbeat_bumps_timestamp(self):
        cs = _make_stream()
        cs._last_heartbeat = 0.0
        cs._on_message({"channel": "heartbeat"})
        assert cs._last_heartbeat > time.monotonic() - 1.0

    def test_ohlc_update_overwrites_candle(self):
        cs = _make_stream()
        # First snapshot
        cs._on_message(
            {
                "channel": "ohlc",
                "type": "snapshot",
                "data": [
                    {
                        "symbol": "SOL/USDC",
                        "close": 80.0,
                        "open": 80.0,
                        "high": 80.0,
                        "low": 80.0,
                        "volume": 10.0,
                    }
                ],
            }
        )
        assert cs.latest_candle("SOL/USDC")["close"] == 80.0
        # Update
        cs._on_message(
            {
                "channel": "ohlc",
                "type": "update",
                "data": [
                    {
                        "symbol": "SOL/USDC",
                        "close": 85.0,
                        "open": 82.0,
                        "high": 86.0,
                        "low": 81.0,
                        "volume": 50.0,
                    }
                ],
            }
        )
        assert cs.latest_candle("SOL/USDC")["close"] == 85.0

    def test_status_message_ignored(self):
        cs = _make_stream()
        cs._last_heartbeat = 12345.0
        cs._on_message({"channel": "status", "data": [{"system": "online"}]})
        # Should not bump heartbeat
        assert cs._last_heartbeat == 12345.0

    def test_subscribe_success_ignored(self):
        cs = _make_stream()
        cs._on_message({"method": "subscribe", "success": True})
        # No crash, no candle stored
        assert cs.latest_candle("SOL/USDC") is None

    def test_non_dict_data_entries_skipped(self):
        cs = _make_stream()
        cs._on_message(
            {
                "channel": "ohlc",
                "type": "update",
                "data": ["not a dict", None, 42],
            }
        )
        assert cs.latest_candle("SOL/USDC") is None


class TestCandleStreamBuildCmd:
    def test_build_cmd_uses_exec(self):
        cs = _make_stream()
        cmd = cs._build_cmd()
        assert cmd.startswith("exec ")


class TestCandleStreamLabel:
    def test_label(self):
        cs = _make_stream()
        assert cs._stream_label() == "CANDLE_WS"


class TestKrakenCliAckNoise:
    def test_real_errors_are_not_noise(self):
        assert _is_kraken_cli_ack_noise("") is False
        assert (
            _is_kraken_cli_ack_noise('{"level":"ERROR","fields":{"message":"subscribe failed"}}')
            is False
        )

    def test_deprecated_exec_fields_are_noise(self):
        line = (
            "cancel_reason is deprecated, use reason; stop_price is deprecated, use trigger_price"
        )
        assert _is_kraken_cli_ack_noise(line) is True


def test_on_candle_callback_invoked():
    stream = CandleStream(pairs=["BTC/USD"], paper=True)
    received = []
    stream.on_candle(lambda pair, candle: received.append((pair, candle)))
    stream._on_message(
        {
            "channel": "ohlc",
            "data": [
                {
                    "symbol": "BTC/USD",
                    "open": 1,
                    "high": 2,
                    "low": 1,
                    "close": 1.5,
                    "volume": 10,
                    "interval_begin": "2024-01-01T00:00:00.000Z",
                }
            ],
        }
    )
    assert len(received) == 1
    pair, candle = received[0]
    assert pair == "BTC/USD"
    assert candle["close"] == 1.5


# ── ticker stream ──
# HYDRA TickerStream Test Suite


PAIRS_ticker_stream = ["SOL/USDC", "SOL/BTC", "BTC/USDC"]


def _make_stream_ticker_stream(paper=False):
    return TickerStream(pairs=PAIRS_ticker_stream, paper=paper)


class TestTickerStreamDispatch:
    def test_heartbeat_bumps_timestamp(self):
        ts = _make_stream_ticker_stream()
        ts._last_heartbeat = 0.0
        ts._on_message({"channel": "heartbeat"})
        assert ts._last_heartbeat > time.monotonic() - 1.0

    def test_ticker_update_overwrites(self):
        ts = _make_stream_ticker_stream()
        ts._on_message(
            {
                "channel": "ticker",
                "type": "snapshot",
                "data": [{"symbol": "SOL/USDC", "bid": 80.0, "ask": 80.1, "last": 80.0}],
            }
        )
        ts._on_message(
            {
                "channel": "ticker",
                "type": "update",
                "data": [{"symbol": "SOL/USDC", "bid": 85.0, "ask": 85.1, "last": 85.0}],
            }
        )
        assert ts.latest_ticker("SOL/USDC")["bid"] == 85.0

    def test_status_message_ignored(self):
        ts = _make_stream_ticker_stream()
        ts._last_heartbeat = 12345.0
        ts._on_message({"channel": "status", "data": [{"system": "online"}]})
        assert ts._last_heartbeat == 12345.0

    def test_non_dict_data_entries_skipped(self):
        ts = _make_stream_ticker_stream()
        ts._on_message(
            {
                "channel": "ticker",
                "type": "update",
                "data": ["not a dict", None],
            }
        )
        assert ts.latest_ticker("SOL/USDC") is None


class TestTickerStreamBuildCmd:
    def test_build_cmd_uses_exec(self):
        ts = _make_stream_ticker_stream()
        cmd = ts._build_cmd()
        assert cmd.startswith("exec ")


class TestTickerStreamPaper:
    def test_paper_mode_healthy(self):
        ts = _make_stream_ticker_stream(paper=True)
        ts.start()
        assert ts.healthy


class TestTickerStreamLabel:
    def test_label(self):
        ts = _make_stream_ticker_stream()
        assert ts._stream_label() == "TICKER_WS"


# ═══════════════════════════════════════════════════════════════
# RUNNER
# ═══════════════════════════════════════════════════════════════

# ── book stream ──
# HYDRA BookStream Test Suite


PAIRS_book_stream = ["SOL/USDC", "SOL/BTC", "BTC/USDC"]


def _make_stream_book_stream(paper=False):
    return BookStream(pairs=PAIRS_book_stream, depth=10, paper=paper)


class TestBookStreamDispatch:
    def test_heartbeat_bumps_timestamp(self):
        bs = _make_stream_book_stream()
        bs._last_heartbeat = 0.0
        bs._on_message({"channel": "heartbeat"})
        assert bs._last_heartbeat > time.monotonic() - 1.0

    def test_compatible_with_order_book_analyzer(self):
        """Book from WS stream should be directly usable by OrderBookAnalyzer."""
        bs = _make_stream_book_stream()
        bs._on_message(
            {
                "channel": "book",
                "type": "snapshot",
                "data": [
                    {
                        "symbol": "SOL/USDC",
                        "bids": [
                            {"price": 82.72, "qty": 10.0},
                            {"price": 82.70, "qty": 10.0},
                            {"price": 82.68, "qty": 10.0},
                        ],
                        "asks": [
                            {"price": 82.78, "qty": 10.0},
                            {"price": 82.80, "qty": 10.0},
                            {"price": 82.82, "qty": 10.0},
                        ],
                    }
                ],
            }
        )
        book = bs.latest_book("SOL/USDC")
        result = OrderBookAnalyzer.analyze(book, "BUY")
        assert result["bid_volume"] > 0
        assert result["ask_volume"] > 0
        assert result["imbalance_ratio"] > 0
        assert result["spread_bps"] > 0

    def test_unknown_symbol_ignored(self):
        bs = _make_stream_book_stream()
        bs._on_message(
            {
                "channel": "book",
                "type": "update",
                "data": [
                    {
                        "symbol": "ETH/USDC",
                        "bids": [{"price": 3500.0, "qty": 1.0}],
                        "asks": [{"price": 3501.0, "qty": 1.0}],
                    }
                ],
            }
        )
        assert bs.latest_book("ETH/USDC") is None

    def test_non_dict_data_entries_skipped(self):
        bs = _make_stream_book_stream()
        bs._on_message(
            {
                "channel": "book",
                "type": "snapshot",
                "data": ["not a dict"],
            }
        )
        assert bs.latest_book("SOL/USDC") is None

    def test_book_channel_bumps_heartbeat(self):
        bs = _make_stream_book_stream()
        bs._last_heartbeat = 0.0
        bs._on_message(
            {
                "channel": "book",
                "type": "snapshot",
                "data": [
                    {
                        "symbol": "SOL/USDC",
                        "bids": [{"price": 82.0, "qty": 1.0}],
                        "asks": [{"price": 83.0, "qty": 1.0}],
                    }
                ],
            }
        )
        assert bs._last_heartbeat > time.monotonic() - 1.0


class TestBookStreamBuildCmd:
    def test_build_cmd(self):
        bs = _make_stream_book_stream()
        cmd = bs._build_cmd()
        assert "ws book" in cmd
        assert "--depth 10" in cmd
        assert "-o json" in cmd
        assert "--snapshot true" in cmd
        assert cmd.startswith("exec ")


class TestBookStreamLabel:
    def test_label(self):
        bs = _make_stream_book_stream()
        assert bs._stream_label() == "BOOK_WS"


# ═══════════════════════════════════════════════════════════════
# RUNNER
# ═══════════════════════════════════════════════════════════════

# ── balance stream ──
# HYDRA BalanceStream Test Suite


def _make_stream_balance_stream(paper=False):
    return BalanceStream(paper=paper)


class TestBalanceStreamDispatch:
    def test_heartbeat_bumps_timestamp(self):
        bs = _make_stream_balance_stream()
        bs._last_heartbeat = 0.0
        bs._on_message({"channel": "heartbeat"})
        assert bs._last_heartbeat > time.monotonic() - 1.0

    def test_snapshot_stores_nonzero_balances(self):
        bs = _make_stream_balance_stream()
        bs._on_message(
            {
                "channel": "balances",
                "type": "snapshot",
                "data": [
                    {"asset": "SOL", "balance": 1.44, "asset_class": "currency"},
                    {"asset": "USDC", "balance": 432.70, "asset_class": "currency"},
                    {"asset": "ETH", "balance": 0.0, "asset_class": "currency"},
                ],
            }
        )
        bal = bs.latest_balances()
        assert bal["SOL"] == 1.44
        assert bal["USDC"] == 432.70
        assert "ETH" not in bal  # zero balance excluded

    def test_equities_filtered_out(self):
        """Equity/ETF assets should not appear in balances."""
        bs = _make_stream_balance_stream()
        bs._on_message(
            {
                "channel": "balances",
                "type": "snapshot",
                "data": [
                    {"asset": "USDC", "balance": 100.0, "asset_class": "currency"},
                    {"asset": "AAPL", "balance": 5.0, "asset_class": "equity"},
                    {"asset": "YBTC", "balance": 2.0, "asset_class": "equity"},
                ],
            }
        )
        bal = bs.latest_balances()
        assert "USDC" in bal
        assert "AAPL" not in bal
        assert "YBTC" not in bal

    def test_status_message_ignored(self):
        bs = _make_stream_balance_stream()
        bs._last_heartbeat = 12345.0
        bs._on_message({"channel": "status", "data": [{"system": "online"}]})
        assert bs._last_heartbeat == 12345.0

    def test_non_dict_data_entries_skipped(self):
        bs = _make_stream_balance_stream()
        bs._on_message(
            {
                "channel": "balances",
                "type": "snapshot",
                "data": ["not a dict", None, 42],
            }
        )
        assert bs.latest_balances() == {}

    def test_missing_asset_skipped(self):
        bs = _make_stream_balance_stream()
        bs._on_message(
            {
                "channel": "balances",
                "type": "snapshot",
                "data": [{"balance": 100.0, "asset_class": "currency"}],  # no "asset"
            }
        )
        assert bs.latest_balances() == {}

    def test_free_unknown_before_snapshot(self):
        bs = _make_stream_balance_stream()
        assert bs.latest_free_balances() is None

    def test_full_hold_free_is_zero_gross_remains(self):
        """Hold covers gross. Free stays 0 in the map; gross is unchanged."""
        bs = _make_stream_balance_stream()
        bs._on_message(
            {
                "channel": "balances",
                "type": "snapshot",
                "data": [
                    {
                        "asset": "USD",
                        "balance": 100.0,
                        "hold_trade": 100.0,
                        "asset_class": "currency",
                    }
                ],
            }
        )
        assert bs.latest_balances()["USD"] == 100.0
        assert bs.latest_free_balances() == {"USD": 0.0}

    def test_partial_hold_nets_free(self):
        bs = _make_stream_balance_stream()
        bs._on_message(
            {
                "channel": "balances",
                "type": "snapshot",
                "data": [
                    {
                        "asset": "USD",
                        "balance": 100.0,
                        "hold_trade": 40.0,
                        "asset_class": "currency",
                    }
                ],
            }
        )
        assert bs.latest_balances()["USD"] == 100.0
        assert bs.latest_free_balances()["USD"] == 60.0

    def test_empty_snapshot_is_known_empty_free(self):
        bs = _make_stream_balance_stream()
        bs._on_message({"channel": "balances", "type": "snapshot", "data": []})
        assert bs.latest_free_balances() == {}
        assert bs.latest_balances() == {}

    def test_balance_drops_to_zero_removed(self):
        bs = _make_stream_balance_stream()
        bs._on_message(
            {
                "channel": "balances",
                "type": "snapshot",
                "data": [{"asset": "SOL", "balance": 1.0, "asset_class": "currency"}],
            }
        )
        assert "SOL" in bs.latest_balances()
        bs._on_message(
            {
                "channel": "balances",
                "type": "update",
                "data": [{"asset": "SOL", "balance": 0.0, "asset_class": "currency"}],
            }
        )
        assert "SOL" not in bs.latest_balances()

    def test_update_before_snapshot_is_partial(self):
        bs = _make_stream_balance_stream()
        bs._on_message(
            {
                "channel": "balances",
                "type": "update",
                "data": [
                    {
                        "asset": "USD",
                        "balance": 100.0,
                        "hold_trade": 100.0,
                        "asset_class": "currency",
                    }
                ],
            }
        )
        assert bs.free_view_is_complete() is False
        assert bs.latest_free_balances()["USD"] == 0.0
        bs._on_message(
            {
                "channel": "balances",
                "type": "snapshot",
                "data": [
                    {
                        "asset": "USD",
                        "balance": 100.0,
                        "hold_trade": 100.0,
                        "asset_class": "currency",
                    },
                    {"asset": "BTC", "balance": 0.01, "asset_class": "currency"},
                ],
            }
        )
        assert bs.free_view_is_complete() is True
        free = bs.latest_free_balances()
        assert free["USD"] == 0.0
        assert free["BTC"] == 0.01
        assert bs.latest_balances()["USD"] == 100.0


class TestBalanceStreamBuildCmd:
    def test_build_cmd(self):
        bs = _make_stream_balance_stream()
        cmd = bs._build_cmd()
        assert "ws balances" in cmd
        assert "-o json" in cmd
        assert "--snapshot true" in cmd
        assert cmd.startswith("exec ")


class TestBalanceStreamLabel:
    def test_label(self):
        bs = _make_stream_balance_stream()
        assert bs._stream_label() == "BALANCE_WS"


def test_reconnect_snapshot_drops_assets_absent_from_it():
    """An asset sold to zero while the stream was down is absent from the
    reconnect snapshot. Merging kept its stale balance (inflated equity and
    the sticky portfolio peak, phantom base for the SELL preflight)."""
    from hydra_streams import BalanceStream

    s = BalanceStream(paper=True)
    s._on_message(
        {
            "channel": "balances",
            "type": "snapshot",
            "data": [{"asset": "USD", "balance": 1000.0}, {"asset": "BTC", "balance": 0.05}],
        }
    )
    assert s.latest_balances() == {"USD": 1000.0, "BTC": 0.05}
    s._on_message(
        {"channel": "balances", "type": "snapshot", "data": [{"asset": "USD", "balance": 3100.0}]}
    )
    assert s.latest_balances() == {"USD": 3100.0}
    assert s.latest_free_balances() == {"USD": 3100.0}


# ── candle relay ──
# Real-time chart feed: CandleStream pushes relay to the dashboard as


class _CaptureBroadcaster:
    def __init__(self):
        self.sent = []

    def broadcast_message(self, msg_type, payload):
        self.sent.append((msg_type, payload))


def _agent():
    a = HydraAgent.__new__(HydraAgent)
    a.broadcaster = _CaptureBroadcaster()
    return a


def test_relay_converts_ws_entry_to_chart_candle():
    a = _agent()
    a._relay_candle_update(
        "SOL/USD",
        {
            "symbol": "SOL/USD",
            "open": "150.1",
            "high": 151.0,
            "low": 149.5,
            "close": 150.7,
            "volume": 12.5,
            "interval_begin": "2026-07-13T18:00:00.000000Z",
        },
    )
    assert len(a.broadcaster.sent) == 1
    msg_type, payload = a.broadcaster.sent[0]
    assert msg_type == "candle_update"
    assert payload["pair"] == "SOL/USD"
    c = payload["candle"]
    assert c["o"] == 150.1 and c["h"] == 151.0
    assert c["l"] == 149.5 and c["c"] == 150.7
    # interval_begin ISO → epoch, matching the tick loop's engine ingestion
    assert isinstance(c["t"], float) and c["t"] == 1783965600.0


def test_relay_numeric_timestamp_passthrough():
    a = _agent()
    a._relay_candle_update(
        "BTC/USD",
        {
            "open": 80000,
            "high": 80100,
            "low": 79900,
            "close": 80050,
            "timestamp": 1783965600,
        },
    )
    assert a.broadcaster.sent[0][1]["candle"]["t"] == 1783965600.0


def test_relay_never_raises_on_junk_or_missing_broadcaster():
    """Runs inside the WS thread — any exception here would be caught by
    the stream's callback guard, but the relay must not even get that far."""
    bare = HydraAgent.__new__(HydraAgent)  # no broadcaster attribute
    bare._relay_candle_update("X/Y", {})
    a = _agent()
    a.broadcaster = None
    a._relay_candle_update("X/Y", {"open": None, "interval_begin": object()})
    a2 = _agent()
    a2._relay_candle_update("X/Y", {"open": None, "high": "", "low": None, "close": None})
    assert a2.broadcaster.sent[0][1]["candle"]["o"] == 0.0


# ── candle finalization ──
# Finished bars must reach the engine in their final form, and a dead


PAIR = "BTC/USD"


def _push(stream, begin, close, low=None):
    stream._on_message(
        {
            "channel": "ohlc",
            "data": [
                {
                    "symbol": PAIR,
                    "interval_begin": begin,
                    "open": 60000.0,
                    "high": max(60100.0, close),
                    "low": low if low is not None else min(59900.0, close),
                    "close": close,
                    "volume": 5.0,
                }
            ],
        }
    )


def test_rollover_keeps_the_final_push_of_the_finished_bar():
    stream = CandleStream([PAIR], interval=60, paper=True)
    _push(stream, "2026-10-01T10:00:00Z", 60050.0)
    _push(stream, "2026-10-01T10:00:00Z", 59300.0, low=59200.0)  # final 10:00 state
    assert stream.latest_closed_candle(PAIR) is None
    _push(stream, "2026-10-01T11:00:00Z", 59310.0)
    closed = stream.latest_closed_candle(PAIR)
    assert closed["close"] == 59300.0 and closed["low"] == 59200.0
    assert stream.latest_candle(PAIR)["interval_begin"] == "2026-10-01T11:00:00Z"


def test_a_late_push_for_an_older_bar_does_not_replace_the_forming_bar():
    stream = CandleStream([PAIR], interval=60, paper=True)
    _push(stream, "2026-10-01T11:00:00Z", 59310.0)
    _push(stream, "2026-10-01T10:00:00Z", 59000.0)
    assert stream.latest_candle(PAIR)["interval_begin"] == "2026-10-01T11:00:00Z"


def test_candle_open_epoch_parses_both_shapes():
    assert candle_open_epoch({"interval_begin": "1970-01-01T00:01:00Z"}) == 60.0
    assert candle_open_epoch({"timestamp": 120}) == 120.0
    assert candle_open_epoch({"interval_begin": "garbage"}) is None
    assert candle_open_epoch(None) is None


class _HealthyStream(CandleStream):
    @property
    def healthy(self):
        return True


def _agent_candle_finalization(stream):
    agent = object.__new__(HydraAgent)
    agent.paper = False
    agent.demo = False
    agent.candle_interval = 60
    agent.engines = {PAIR: HydraEngine(initial_balance=1000.0, asset=PAIR)}
    agent.candle_stream = stream
    agent._daily_loaded = {PAIR: int(time.time() // 86400)}
    agent._resting_entry = lambda pair: None
    return agent


def test_fetch_and_tick_rewrites_the_finished_bar_with_its_true_close():
    stream = _HealthyStream([PAIR], interval=60, paper=True)
    agent = _agent_candle_finalization(stream)
    eng = agent.engines[PAIR]
    _push(stream, "2026-10-01T10:00:00Z", 60050.0)
    agent._fetch_and_tick(PAIR)  # tick at 10:55 sees the truncated bar
    assert eng.candles[-1].close == 60050.0
    _push(stream, "2026-10-01T10:00:00Z", 59300.0, low=59200.0)
    _push(stream, "2026-10-01T11:00:00Z", 59310.0)
    agent._fetch_and_tick(PAIR)  # tick at 11:03
    ten = [
        c
        for c in eng.candles
        if c.timestamp == candle_open_epoch({"interval_begin": "2026-10-01T10:00:00Z"})
    ][0]
    assert ten.close == 59300.0 and ten.low == 59200.0
    assert eng.candles[-1].close == 59310.0


def test_live_pair_ticks_from_the_cli_when_the_stream_is_dead():
    stream = CandleStream([PAIR], interval=60, paper=False)  # never started
    agent = _agent_candle_finalization(stream)
    rows = [
        {
            "timestamp": 1_700_000_000 + 3600 * i,
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0 + i,
            "volume": 1.0,
        }
        for i in range(3)
    ]
    with (
        mock.patch.object(KrakenCLI, "ohlc", return_value=rows) as ohlc,
        mock.patch("hydra_agent.time.sleep"),
    ):
        state = agent._fetch_and_tick(PAIR)
    assert ohlc.call_count == 1
    assert state is not None
    assert agent.engines[PAIR].candles[-1].close == 102.0


def test_daily_history_is_reloaded_when_the_day_changes_and_retried_until_it_loads():
    agent = _agent_candle_finalization(CandleStream([PAIR], interval=60, paper=False))
    eng = agent.engines[PAIR]
    today = int(time.time() // 86400)
    truth = [{"timestamp": (today - k) * 86400, "close": 100.0 + k} for k in range(9, -1, -1)]
    # Asleep across two midnights: one close is stale and one day is missing.
    eng.seed_daily_closes(truth[:6])
    eng.seed_daily_closes([{"timestamp": (today - 3) * 86400, "close": 55.0}])
    agent._daily_loaded = {PAIR: today - 3}
    replies = iter([[], truth])  # fails, loads, and is then done for the day
    with (
        mock.patch.object(
            KrakenCLI,
            "ohlc",
            side_effect=lambda _p, interval: next(replies) if interval > 60 else [],
        ),
        mock.patch("hydra_agent.time.sleep"),
    ):
        for _ in range(3):
            agent._fetch_and_tick(PAIR)
    assert eng._daily_closes == [(today - k, 100.0 + k) for k in range(9, -1, -1)]
