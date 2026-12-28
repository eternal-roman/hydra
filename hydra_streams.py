"""Hydra WebSocket Streams."""

import json
import queue
import subprocess
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from hydra_kraken_cli import KrakenCLI

# kraken-cli v0.4.1 still requests deprecated WS fields; Kraken ACKs with
# a WARN. We already prefer interval_begin / reason on ingest. Not a
# stream failure — printing every subscribe ACK looks like a crash.
_KRAKEN_CLI_ACK_NOISE = (
    "timestamp is deprecated",
    "cancel_reason is deprecated",
    "stop_price is deprecated",
)


def candle_open_epoch(entry: Optional[Dict[str, Any]]) -> Optional[float]:
    """Bar-open epoch of a WS ohlc entry (`interval_begin` ISO or numeric
    `timestamp`), or None when the entry carries neither."""
    if not isinstance(entry, dict):
        return None
    raw = entry.get("interval_begin") or entry.get("timestamp")
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str) and raw:
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _is_kraken_cli_ack_noise(line: str) -> bool:
    """True for known kraken-cli subscribe ACK deprecation warnings."""
    if not line:
        return False
    return any(marker in line for marker in _KRAKEN_CLI_ACK_NOISE)


# ═══════════════════════════════════════════════════════════════
# BASE STREAM — shared WS subprocess/reader/health infrastructure
# ═══════════════════════════════════════════════════════════════


class BaseStream:
    """Shared infrastructure for all Kraken WS CLI subprocess streams.

    Subclasses override:
        _build_cmd() -> str   — the kraken command body (see wrap_shell)
        _on_message(msg)      — handle one parsed JSON message
        _stream_label() -> str — short label for log lines (e.g. "EXECSTREAM")
    """

    HEARTBEAT_TIMEOUT_S = 30.0
    READER_JOIN_TIMEOUT_S = 5.0
    RESTART_COOLDOWN_S = 30.0
    # kraken-cli 0.4.1 swallows Event::Heartbeat at the JSON sink
    # (`src/sink/driver.rs`: stdout is command data only). Public
    # market streams still get frequent ohlc/ticker/book frames, so a
    # 30s stdout silence is a real stall. Private streams (executions,
    # balances) are quiet by design after the snapshot — requiring a
    # stdout heartbeat restarted them every 300s tick and dropped fills.
    STDOUT_HEARTBEAT_REQUIRED = True

    def __init__(self, paper: bool = False):
        self.paper = paper
        self._proc: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._last_heartbeat: float = 0.0
        self._started_at: float = 0.0
        self._got_data: bool = False
        self._lock = threading.Lock()
        self._shutdown = threading.Event()
        self._reader_exit_reason: Optional[str] = None
        # -inf, not 0.0: time.monotonic() counts from boot, so on a host up
        # for less than RESTART_COOLDOWN_S a 0.0 sentinel reads as "just
        # restarted" and suppresses the first auto-restart of a dead stream.
        self._last_restart_attempt: float = float("-inf")
        self._restart_count: int = 0

    def _build_cmd(self) -> str:
        """Return the kraken command body to run. Subclasses must override.

        ``KrakenCLI.wrap_shell`` runs it inside WSL on Windows. On Linux
        and macOS it runs ``kraken`` from PATH as a direct argv, or under
        ``bash -c`` when the body uses shell operators.
        """
        raise NotImplementedError

    def _on_message(self, msg: Dict[str, Any]) -> None:
        """Handle one parsed JSON message. Subclasses must override."""
        raise NotImplementedError

    def _stream_label(self) -> str:
        """Short label for log lines. Override for a better name."""
        return "STREAM"

    def _on_heartbeat(self) -> None:
        """Bump the heartbeat timestamp. Call from _on_message on any
        liveness-indicating traffic."""
        self._last_heartbeat = time.monotonic()
        self._got_data = True

    # ───────── lifecycle ─────────

    def start(self) -> bool:
        """Spawn the subprocess and reader/stderr threads. Returns True on success."""
        if self.paper:
            self._last_heartbeat = time.monotonic()
            return True
        self._shutdown.clear()
        self._reader_exit_reason = None
        # Reset liveness BEFORE spawn. Clearing `_got_data` after the
        # reader thread starts races a snapshot frame that already set
        # it True — the next health check then treated a live private
        # stream as "no data since start" and restarted it.
        self._got_data = False
        self._started_at = 0.0
        self._on_start_reset()
        label = self._stream_label()
        # Credentials stay in the child environment, never on argv.
        # Windows wraps the body in WSL (WSLENV). Linux and macOS run
        # kraken from PATH. These subprocesses live for the whole session.
        cmd, env = KrakenCLI.wrap_shell(f"source ~/.cargo/env && {self._build_cmd()}")
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=1,
                text=True,
                env=env,
            )
        except Exception as e:
            print(f"  [{label}] failed to spawn subprocess: {type(e).__name__}: {e}")
            return False
        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name=f"{label}-reader",
            daemon=True,
        )
        self._reader_thread.start()
        self._stderr_thread = threading.Thread(
            target=self._stderr_loop,
            name=f"{label}-stderr",
            daemon=True,
        )
        self._stderr_thread.start()
        now = time.monotonic()
        self._last_heartbeat = now
        self._started_at = now
        print(f"  [{label}] stream started")
        return True

    def _on_start_reset(self) -> None:
        """Hook for subclasses to reset state on (re)start. Called before spawn."""
        pass

    def stop(self) -> None:
        """Terminate subprocess, join reader and stderr threads. Idempotent."""
        self._shutdown.set()
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    self._proc.kill()
                except Exception as e:
                    import logging

                    logging.warning(f"Ignored exception: {e}")
            except Exception as e:
                import logging

                logging.warning(f"Ignored exception: {e}")
            self._proc = None
        for attr in ("_reader_thread", "_stderr_thread"):
            t = getattr(self, attr, None)
            if t is not None:
                try:
                    t.join(timeout=self.READER_JOIN_TIMEOUT_S)
                except Exception as e:
                    import logging

                    logging.warning(f"Ignored exception: {e}")
                setattr(self, attr, None)

    @property
    def healthy(self) -> bool:
        return self.health_status()[0]

    def health_status(self) -> Tuple[bool, str]:
        if self.paper:
            return True, ""
        if self._proc is None:
            return False, "subprocess not started"
        rc = self._proc.poll()
        if rc is not None:
            return False, f"subprocess exited (rc={rc})"
        if self._reader_thread is None or not self._reader_thread.is_alive():
            reason = self._reader_exit_reason or "exited (reason unknown)"
            return False, f"reader thread {reason}"
        if self.STDOUT_HEARTBEAT_REQUIRED:
            age = time.monotonic() - self._last_heartbeat
            if age > self.HEARTBEAT_TIMEOUT_S:
                return False, (
                    f"no heartbeat for {age:.0f}s (threshold {self.HEARTBEAT_TIMEOUT_S:.0f}s)"
                )
        elif not self._got_data:
            started = self._started_at or self._last_heartbeat
            age = time.monotonic() - started if started else self.HEARTBEAT_TIMEOUT_S + 1
            if age > self.HEARTBEAT_TIMEOUT_S:
                return False, (
                    f"no data since start for {age:.0f}s "
                    f"(threshold {self.HEARTBEAT_TIMEOUT_S:.0f}s)"
                )
        return True, ""

    def ensure_healthy(self) -> Tuple[bool, str]:
        if self.paper:
            return True, ""
        healthy, reason = self.health_status()
        if healthy:
            return True, ""
        now = time.monotonic()
        if now - self._last_restart_attempt < self.RESTART_COOLDOWN_S:
            return healthy, reason
        self._last_restart_attempt = now
        self._restart_count += 1
        label = self._stream_label()
        print(f"  [{label}] auto-restart #{self._restart_count}: {reason}")
        try:
            self.stop()
        except Exception as e:
            print(f"  [{label}] stop during restart failed: {type(e).__name__}: {e}")
        if not self.start():
            return False, "restart spawn failed"
        new_healthy, new_reason = self.health_status()
        if new_healthy:
            self._on_restart_success()
        return new_healthy, new_reason

    def _on_restart_success(self) -> None:
        """Hook for subclasses to run post-restart logic (e.g. reconciliation)."""
        pass

    # ───────── reader thread ─────────

    def _reader_loop(self) -> None:
        assert self._proc is not None
        label = self._stream_label()
        exit_reason = "EOF (subprocess closed stdout)"
        try:
            for raw in self._proc.stdout:  # type: ignore[union-attr]
                if self._shutdown.is_set():
                    exit_reason = "shutdown signal"
                    break
                line = raw.rstrip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    print(f"  [{label}] non-JSON line: {line[:120]}")
                    continue
                if "error" in msg:
                    print(f"  [{label}] FATAL: WS error from kraken: {msg}")
                elif "errorMessage" in msg:
                    print(f"  [{label}] FATAL: WS error from kraken: {msg}")
                self._on_message(msg)
        except Exception as e:
            exit_reason = f"crashed: {type(e).__name__}: {e}"
            if not self._shutdown.is_set():
                print(f"  [{label}] reader thread error: {type(e).__name__}: {e}")
        finally:
            self._reader_exit_reason = exit_reason
            if not self._shutdown.is_set():
                print(f"  [{label}] reader thread exited: {exit_reason}")

    def _stderr_loop(self) -> None:
        if self._proc is None or self._proc.stderr is None:
            return
        label = self._stream_label()
        try:
            for raw in self._proc.stderr:  # type: ignore[union-attr]
                if self._shutdown.is_set():
                    break
                line = raw.rstrip()
                if line and not _is_kraken_cli_ack_noise(line):
                    print(f"  [{label} stderr] {line[:200]}")
        except Exception as e:
            if not self._shutdown.is_set():
                print(f"  [{label}] stderr reader error: {type(e).__name__}: {e}")


# ═══════════════════════════════════════════════════════════════
# CANDLE STREAM — kraken ws ohlc push-based candle updates
# ═══════════════════════════════════════════════════════════════


class CandleStream(BaseStream):
    """Push-based OHLC candle stream. Subscribes to all traded pairs in one
    WS connection, stores the latest candle per pair, and exposes it via
    latest_candle(pair). Falls back to REST ohlc() when unhealthy."""

    # Reverse map: WS symbol (e.g. "SOL/USD", "SOL/BTC") → friendly pair.
    # Built dynamically from the pairs list at init.

    def __init__(self, pairs: List[str], interval: int = 5, paper: bool = False):
        super().__init__(paper=paper)
        self._pairs = list(pairs)
        self._interval = interval
        self._latest: Dict[str, dict] = {}
        # Final push of the previous interval per pair. `_latest` is
        # overwritten by the first push of a new bar, so a 300s tick only
        # ever saw a finished bar as it stood up to 5 minutes before close:
        # every engine bar and daily close carried a truncated close/high/low
        # while the tape (and so the backtest) stored the true bar.
        self._last_closed: Dict[str, dict] = {}
        # Build symbol → friendly pair reverse map.
        # WS v2 returns symbols like "SOL/BTC", "BTC/USD" (canonical names).
        self._symbol_map: Dict[str, str] = {}
        for p in pairs:
            ws_name = KrakenCLI._resolve_ws_pair(p)
            self._symbol_map[p] = p
            self._symbol_map[ws_name] = p
        self._candle_callbacks: list = []

    def on_candle(self, callback) -> None:
        """Register a callback fired on each push: callback(pair: str, candle: dict).

        Callbacks must be fast and non-blocking — they run inside the WS thread,
        wrapped in try/except so a bad subscriber cannot kill the stream.

        Registration order:
        - Safe to call BEFORE start(): callbacks accumulate in _candle_callbacks
          and fire as soon as the WS connection delivers its first candle. No
          startup race; no "missed early candles" failure mode.
        - Safe to call AFTER start(): the dispatch loop snapshots the list under
          lock on every message, so newly-registered callbacks pick up on the
          next candle.
        """
        with self._lock:
            self._candle_callbacks.append(callback)

    def _build_cmd(self) -> str:
        ws_pairs = [KrakenCLI._resolve_ws_pair(p) for p in self._pairs]
        pairs_str = " ".join(ws_pairs)
        return (
            f"exec kraken ws ohlc {pairs_str} --interval {self._interval} -o json --snapshot true"
        )

    def _stream_label(self) -> str:
        return "CANDLE_WS"

    def _on_message(self, msg: Dict[str, Any]) -> None:
        channel = msg.get("channel")
        if channel == "heartbeat":
            self._on_heartbeat()
            return
        if channel != "ohlc":
            # status, subscribe confirmations — bump heartbeat on status
            if channel == "status":
                return
            if msg.get("method") == "subscribe":
                if not msg.get("success"):
                    print(f"  [CANDLE_WS] subscribe failed: {msg}")
                return
            return
        self._on_heartbeat()
        for entry in msg.get("data", []):
            if not isinstance(entry, dict):
                continue
            symbol = entry.get("symbol", "")
            pair = self._symbol_map.get(symbol)
            if pair:
                with self._lock:
                    prev = self._latest.get(pair)
                    prev_ts = candle_open_epoch(prev)
                    new_ts = candle_open_epoch(entry)
                    if (
                        prev is not None
                        and prev_ts is not None
                        and new_ts is not None
                        and new_ts > prev_ts
                    ):
                        self._last_closed[pair] = prev
                    if prev is None or prev_ts is None or new_ts is None or new_ts >= prev_ts:
                        self._latest[pair] = entry
                    cbs = list(self._candle_callbacks)
                for cb in cbs:
                    try:
                        cb(pair, entry)
                    except Exception as e:
                        print(f"  [CANDLE_WS] callback error: {type(e).__name__}: {e}")

    def latest_candle(self, pair: str) -> Optional[Dict[str, Any]]:
        """Return the most recent candle for the given pair, or None."""
        with self._lock:
            return self._latest.get(pair)

    def latest_closed_candle(self, pair: str) -> Optional[Dict[str, Any]]:
        """Final state of the bar before the forming one, or None."""
        with self._lock:
            return self._last_closed.get(pair)


# ═══════════════════════════════════════════════════════════════
# TICKER STREAM — kraken ws ticker push-based price updates
# ═══════════════════════════════════════════════════════════════


class TickerStream(BaseStream):
    """Push-based ticker stream. Subscribes to all traded pairs in one WS
    connection, stores the latest ticker per pair, and exposes it via
    latest_ticker(pair). Falls back to REST ticker() when unhealthy."""

    def __init__(self, pairs: List[str], paper: bool = False):
        super().__init__(paper=paper)
        self._pairs = list(pairs)
        self._latest: Dict[str, dict] = {}
        self._symbol_map: Dict[str, str] = {}
        for p in pairs:
            ws_name = KrakenCLI._resolve_ws_pair(p)
            self._symbol_map[p] = p
            self._symbol_map[ws_name] = p

    def _build_cmd(self) -> str:
        ws_pairs = [KrakenCLI._resolve_ws_pair(p) for p in self._pairs]
        pairs_str = " ".join(ws_pairs)
        return f"exec kraken ws ticker {pairs_str} -o json --snapshot true"

    def _stream_label(self) -> str:
        return "TICKER_WS"

    def _on_message(self, msg: Dict[str, Any]) -> None:
        channel = msg.get("channel")
        if channel == "heartbeat":
            self._on_heartbeat()
            return
        if channel != "ticker":
            if channel == "status":
                return
            if msg.get("method") == "subscribe":
                if not msg.get("success"):
                    print(f"  [TICKER_WS] subscribe failed: {msg}")
                return
            return
        self._on_heartbeat()
        for entry in msg.get("data", []):
            if not isinstance(entry, dict):
                continue
            symbol = entry.get("symbol", "")
            pair = self._symbol_map.get(symbol)
            if pair:
                with self._lock:
                    self._latest[pair] = entry

    def latest_ticker(self, pair: str) -> Optional[Dict[str, Any]]:
        """Return the most recent ticker for the given pair, or None."""
        with self._lock:
            return self._latest.get(pair)


# ═══════════════════════════════════════════════════════════════
# BOOK STREAM — kraken ws book push-based order book updates
# ═══════════════════════════════════════════════════════════════


class BookStream(BaseStream):
    """Push-based order book stream. Subscribes to all traded pairs in one WS
    connection, stores the latest book per pair, and exposes it via
    latest_book(pair) in the REST-compatible format that OrderBookAnalyzer
    expects: {"bids": [[price, qty, ts], ...], "asks": [[price, qty, ts], ...]}.

    WS book snapshots include a checksum for integrity; we store the raw
    snapshot/update data and convert to REST format on read."""

    def __init__(self, pairs: List[str], depth: int = 10, paper: bool = False):
        super().__init__(paper=paper)
        self._pairs = list(pairs)
        self._depth = depth
        self._latest: Dict[str, dict] = {}
        self._symbol_map: Dict[str, str] = {}
        for p in pairs:
            ws_name = KrakenCLI._resolve_ws_pair(p)
            self._symbol_map[p] = p
            self._symbol_map[ws_name] = p

    def _build_cmd(self) -> str:
        ws_pairs = [KrakenCLI._resolve_ws_pair(p) for p in self._pairs]
        pairs_str = " ".join(ws_pairs)
        return f"exec kraken ws book {pairs_str} --depth {self._depth} -o json --snapshot true"

    def _stream_label(self) -> str:
        return "BOOK_WS"

    def _on_message(self, msg: Dict[str, Any]) -> None:
        channel = msg.get("channel")
        if channel == "heartbeat":
            self._on_heartbeat()
            return
        if channel != "book":
            if channel == "status":
                return
            if msg.get("method") == "subscribe":
                if not msg.get("success"):
                    print(f"  [BOOK_WS] subscribe failed: {msg}")
                return
            return
        self._on_heartbeat()
        for entry in msg.get("data", []):
            if not isinstance(entry, dict):
                continue
            symbol = entry.get("symbol", "")
            pair = self._symbol_map.get(symbol)
            if not pair:
                continue

            # Convert WS format {price, qty} dicts to REST format [price, qty, 0]
            # so OrderBookAnalyzer works unchanged. Skip malformed levels rather
            # than crash the reader thread on a single bad row.
            def _as_level(d):
                try:
                    return [float(d.get("price", 0)), float(d.get("qty", 0)), 0]
                except (TypeError, ValueError):
                    return None

            bids = []
            for b in entry.get("bids", []):
                if isinstance(b, dict):
                    lv = _as_level(b)
                    if lv is not None:
                        bids.append(lv)
            asks = []
            for a in entry.get("asks", []):
                if isinstance(a, dict):
                    lv = _as_level(a)
                    if lv is not None:
                        asks.append(lv)
            with self._lock:
                self._latest[pair] = {"bids": bids, "asks": asks}

    def latest_book(self, pair: str) -> Optional[Dict[str, Any]]:
        """Return the latest order book for the pair in REST-compatible format,
        or None if no data available."""
        with self._lock:
            return self._latest.get(pair)


# ═══════════════════════════════════════════════════════════════
# BALANCE STREAM — kraken ws balances push-based balance updates
# ═══════════════════════════════════════════════════════════════


class BalanceStream(BaseStream):
    """Push-based balance stream. Receives real-time balance updates for all
    assets. latest_balances() returns {asset: amount} for non-zero currency
    balances, matching the shape of KrakenCLI.balance().

    WS returns asset names like "BTC", "USD", "USDC", "SOL" etc.
    We normalize via KrakenCLI._normalize_asset so callers see canonical names.
    Only currency assets are included (equities/ETFs filtered out)."""

    def __init__(self, paper: bool = False):
        super().__init__(paper=paper)
        self._balances: Dict[str, float] = {}
        self._free: Dict[str, float] = {}
        # False until a balances payload is applied. An empty free map
        # before that is "no data" (fail open); after it, empty or 0
        # means nothing is spendable.
        self._free_seen: bool = False
        # False until a snapshot. An update before that is partial:
        # assets it does not mention are not known to be zero.
        self._free_complete: bool = False
        # Net deposits and withdrawals the agent has not taken yet, by asset.
        self._cash_flows: Dict[str, float] = {}

    def _build_cmd(self) -> str:
        return "exec kraken ws balances -o json --snapshot true"

    def _stream_label(self) -> str:
        return "BALANCE_WS"

    STDOUT_HEARTBEAT_REQUIRED = False

    def _on_message(self, msg: Dict[str, Any]) -> None:
        channel = msg.get("channel")
        if channel == "heartbeat":
            self._on_heartbeat()
            return
        if channel != "balances":
            if channel == "status":
                return
            if msg.get("method") == "subscribe":
                if not msg.get("success"):
                    print(f"  [BALANCE_WS] subscribe failed: {msg}")
                return
            return
        self._on_heartbeat()
        data = msg.get("data", [])
        if not isinstance(data, list):
            return
        # Explicit empty snapshot: no currency rows. Successful read,
        # not a missing payload — callers must not fall open to gross.
        if len(data) == 0 and "data" in msg:
            # Only a snapshot is a full read. An empty update must not
            # wipe spendability or look like "everything is on hold".
            if msg.get("type") == "snapshot":
                with self._lock:
                    self._balances.clear()
                    self._free.clear()
                    self._free_seen = True
                    self._free_complete = True
            return
        # A snapshot is a complete read: rows absent from it are gone (an
        # asset sold to zero while the stream was down). Merging it into the
        # old maps kept that stale balance, which inflated gross equity and
        # the sticky portfolio peak, and showed the SELL preflight phantom
        # base. Rows are parsed first and swapped in under one lock, so a
        # reader never sees a half-built map and a drawdown that did not happen.
        is_snapshot = msg.get("type") == "snapshot"
        parsed: List[Tuple[str, float, float]] = []
        flows: List[Tuple[str, float]] = []
        for entry in data:
            if not isinstance(entry, dict):
                continue
            # Only include currency assets (skip equities/ETFs)
            if entry.get("asset_class", "currency") != "currency":
                continue
            asset = entry.get("asset", "")
            balance = entry.get("balance")
            if not asset or balance is None:
                continue
            normalized = KrakenCLI._normalize_asset(asset)
            try:
                bal = float(balance)
            except (TypeError, ValueError):
                # Malformed balance value — skip this entry rather than crash
                # the reader thread (which would force a stream restart).
                continue
            # `balance` is GROSS: it still counts quote currency locked behind
            # our own resting post-only orders. Track the hold separately so
            # callers can pick the right one — equity/drawdown need GROSS
            # (held funds are still ours), sizing needs FREE (held funds are
            # already committed). Absent/unparseable hold ⇒ free == gross.
            # Free 0 is kept while gross is still > 0. Dropping it made the
            # free map empty, which callers treated as "no data" and then
            # sized against this gross figure.
            free = bal
            for _hk in KrakenCLI._HELD_KEYS:
                if _hk in entry:
                    try:
                        free = max(0.0, bal - max(0.0, float(entry[_hk])))
                    except (TypeError, ValueError):
                        free = bal
                    break
            parsed.append((normalized, bal, free))
            if entry.get("category") in ("deposit", "withdrawal"):  # its `type` is renamed
                try:
                    net = float(entry.get("amount") or 0.0) - float(entry.get("fee") or 0.0)
                except (TypeError, ValueError):
                    net = 0.0
                flows.append((normalized, net))
        with self._lock:
            for normalized, net in flows:
                self._cash_flows[normalized] = self._cash_flows.get(normalized, 0.0) + net
            balances = {} if is_snapshot else dict(self._balances)
            free_map = {} if is_snapshot else dict(self._free)
            for normalized, bal, free in parsed:
                if bal > 0:
                    balances[normalized] = bal
                    free_map[normalized] = free
                else:
                    balances.pop(normalized, None)
                    free_map.pop(normalized, None)
            self._balances = balances
            self._free = free_map
            # An update carrying no currency rows is not a free-balance read.
            if parsed or is_snapshot:
                self._free_seen = True
            if is_snapshot:
                self._free_complete = True

    def latest_balances(self) -> Dict[str, float]:
        """Return {asset: amount} for non-zero GROSS currency balances.

        Gross on purpose: equity, peak equity and drawdown must
        count funds locked in resting orders as ours. Use
        `latest_free_balances()` for anything that decides how much to spend.
        """
        with self._lock:
            return dict(self._balances)

    def latest_free_balances(self) -> Optional[Dict[str, float]]:
        """Return {asset: spendable} — gross minus funds held in open orders.

        None before any balances payload (callers fail open to gross).
        After a payload, {} or an explicit 0.0 is a successful read:
        nothing is spendable. 0.0 stays in the map while gross is non-zero
        so a fully locked asset is not mistaken for a missing feed.
        """
        with self._lock:
            if not self._free_seen:
                return None
            return dict(self._free)

    def take_cash_flow(self, asset: str) -> float:
        """Net amount of `asset` deposited or withdrawn since the last call.

        Kraken labels each one, so a fill or a fee never counts. A reconnect
        sends balances without labels: the next start counts what it missed.
        """
        with self._lock:
            return self._cash_flows.pop(asset, 0.0)

    def free_view_is_complete(self) -> bool:
        """True after a balances snapshot (or an explicit empty one).

        Until then the free map is a partial update: a quote it does not
        mention is unknown, not zero.
        """
        with self._lock:
            return self._free_complete


# ═══════════════════════════════════════════════════════════════
# EXECUTION STREAM — kraken ws executions push reconciler
# ═══════════════════════════════════════════════════════════════

# Relative tolerance for "fully filled" classification. Kept at dust level:
# on a genuine full fill Kraken reports vol_exec == placed to exchange
# precision (float noise ~1e-12), so 1e-6 absorbs that noise while routing any
# real shortfall (even ~0.001%) to the PARTIALLY_FILLED path. The previous 1%
# value mis-classified near-full fills (e.g. 99.5% of placed) as FILLED, which
# skips reconcile_partial_fill and leaves the engine permanently over-committed
# by the shortfall — a small but accumulating position/PnL drift.
FILL_TOLERANCE = 1e-6


def _is_fully_filled(vol_exec: float, placed: float, tolerance: float = FILL_TOLERANCE) -> bool:
    """Shared fill-detection: True if vol_exec is within `tolerance` of the
    placed amount. Used by ExecutionStream, restart-gap reconciliation, and
    resume reconciliation so all paths agree. A genuine partial fill (vol_exec
    materially below placed) returns False so the caller reconciles the engine
    down to the real fill amount."""
    if placed <= 0:
        return False
    return abs(vol_exec - placed) / placed < tolerance


class ExecutionStream(BaseStream):
    """Consumes `kraken ws executions` and delivers push-based lifecycle
    events to the agent tick loop.

    Correlation keys: order_id (from REST placement response) is primary;
    order_userref (numeric tag we passed on placement) is fallback. Both
    are checked — whichever arrives first resolves the match.

    Paper mode uses paper=True which short-circuits start() and lets the
    place_order helper emit synthetic terminal events directly into the
    event queue. No subprocess is spawned.
    """

    def __init__(self, paper: bool = False):
        super().__init__(paper=paper)
        self._event_queue: "queue.Queue[tuple]" = queue.Queue()
        self._known_orders: Dict[str, dict] = {}
        self._userref_to_order_id: Dict[int, str] = {}
        self._last_sequence: Optional[int] = None
        self._pending_reconciliation: List[Dict[str, Any]] = []

    def _build_cmd(self) -> str:
        return "exec kraken ws executions -o json --snap-orders true --snap-trades true"

    def _stream_label(self) -> str:
        return "EXECSTREAM"

    STDOUT_HEARTBEAT_REQUIRED = False

    def _on_start_reset(self) -> None:
        # Reset sequence on (re)start — new WS connection starts at seq 1.
        # _known_orders intentionally NOT cleared — in-flight orders must
        # survive restarts for snapshot replay to finalize them.
        self._last_sequence = None

    def _on_message(self, msg: Dict[str, Any]) -> None:
        channel = msg.get("channel")
        if channel == "heartbeat":
            self._on_heartbeat()
            return
        if channel == "status":
            return
        if msg.get("method") == "subscribe":
            if not msg.get("success"):
                print(f"  [EXECSTREAM] subscribe failed: {msg}")
            return
        if channel != "executions":
            return
        self._on_heartbeat()
        seq = msg.get("sequence")
        if isinstance(seq, int):
            if self._last_sequence is not None and seq != self._last_sequence + 1:
                print(
                    f"  [EXECSTREAM] sequence gap {self._last_sequence}->{seq} "
                    f"(executions may have been dropped; waiting for next snapshot)"
                )
            self._last_sequence = seq
        msg_type = msg.get("type")
        data = msg.get("data") or []
        if not isinstance(data, list):
            return
        for entry in data:
            if isinstance(entry, dict):
                self._event_queue.put((msg_type or "update", entry))

    def _on_restart_success(self) -> None:
        try:
            gap_events = self.reconcile_restart_gap()
            if gap_events:
                self._pending_reconciliation.extend(gap_events)
        except Exception as e:
            print(f"  [EXECSTREAM] restart-gap reconcile failed: {type(e).__name__}: {e}")

    # ───────── restart-gap reconciliation ─────────

    def reconcile_restart_gap(self) -> List[Dict[str, Any]]:
        """Query Kraken for orders in _known_orders that may have filled or
        cancelled while the execution stream was down."""
        if self.paper or not self._known_orders:
            return []

        with self._lock:
            order_ids = [o for o in self._known_orders if not o.startswith(self.PENDING_PREFIX)]
        if not order_ids:
            return []

        terminal_events: List[Dict[str, Any]] = []
        BATCH = 20

        for i in range(0, len(order_ids), BATCH):
            batch = order_ids[i : i + BATCH]
            time.sleep(2)
            resp = KrakenCLI.query_orders(*batch, trades=True)
            if not isinstance(resp, dict) or "error" in resp:
                continue

            for txid, order_info in resp.items():
                if not isinstance(order_info, dict):
                    continue
                with self._lock:
                    known = self._known_orders.get(txid)
                if not known:
                    continue

                status = order_info.get("status", "")
                if status not in ("closed", "canceled", "expired"):
                    continue

                vol_exec = float(order_info.get("vol_exec") or 0)
                placed = known["placed_amount"]
                raw_price = float(order_info.get("price") or 0)
                avg_price = raw_price if raw_price > 0 else None
                fee = float(order_info.get("fee") or 0)

                if status == "closed":
                    state = "FILLED" if _is_fully_filled(vol_exec, placed) else "PARTIALLY_FILLED"
                elif vol_exec > 0:
                    state = "PARTIALLY_FILLED"
                else:
                    state = "CANCELLED_UNFILLED"

                event = {
                    "order_id": txid,
                    "journal_index": known["journal_index"],
                    "engine_ref": known["engine_ref"],
                    "pre_trade_snapshot": known["pre_trade_snapshot"],
                    "placed_amount": placed,
                    "pair": known["pair"],
                    "side": known["side"],
                    "state": state,
                    "vol_exec": vol_exec,
                    "avg_fill_price": avg_price,
                    "fee_quote": fee,
                    "terminal_reason": f"reconciled after stream restart ({status})",
                    "exec_ids": [],
                    "timestamp": order_info.get("closetm") or order_info.get("opentm"),
                }
                terminal_events.append(event)
                with self._lock:
                    self._known_orders.pop(txid, None)

        if terminal_events:
            print(f"  [EXECSTREAM] reconciled {len(terminal_events)} order(s) after restart gap")
        return terminal_events

    # ───────── registration ─────────

    # Key prefix for a placement whose txid we never received (CLI timeout
    # after Kraken accepted it). Replaced by the real txid the first time an
    # execution entry carrying our order_userref arrives.
    PENDING_PREFIX = "userref:"

    def register(
        self,
        *,
        order_id: Optional[str],
        userref: Optional[int],
        journal_index: int,
        pair: str,
        side: str,
        placed_amount: float,
        engine_ref: Any,
        pre_trade_snapshot: Any,
    ) -> None:
        """Correlate an in-flight placement with its journal entry and
        rollback handle.

        With no usable txid ('unknown' or None) the order is tracked by its
        userref under a PENDING_PREFIX key until an execution entry names the
        txid. Without a userref either, it cannot be correlated at all and
        registration is skipped."""
        if order_id and order_id != "unknown":
            key = order_id
        elif userref is not None:
            key = f"{self.PENDING_PREFIX}{int(userref)}"
        else:
            return
        order_id = key
        with self._lock:
            self._known_orders[order_id] = {
                "order_id": order_id,
                "userref": userref,
                "journal_index": journal_index,
                "pair": pair,
                "side": side,
                "placed_amount": float(placed_amount),
                "engine_ref": engine_ref,
                "pre_trade_snapshot": pre_trade_snapshot,
                "registered_at": time.time(),
                "vol_exec_running": 0.0,
                "cost_running": 0.0,
                "fee_running": 0.0,
                "exec_ids": [],
            }
            if userref is not None:
                self._userref_to_order_id[int(userref)] = order_id

    def learned_order_id(self, userref: Optional[int]) -> Optional[str]:
        """Real txid the stream has seen for `userref`, else None."""
        if userref is None:
            return None
        try:
            key = int(userref)
        except (TypeError, ValueError):
            return None
        with self._lock:
            oid = self._userref_to_order_id.get(key)
        if not oid or oid.startswith(self.PENDING_PREFIX):
            return None
        return oid

    def is_tracking(self, order_id: Optional[str] = None, userref: Optional[int] = None) -> bool:
        """True when a terminal event for this order can still arrive here."""
        with self._lock:
            if order_id and order_id in self._known_orders:
                return True
            if userref is not None:
                try:
                    return int(userref) in self._userref_to_order_id
                except (TypeError, ValueError):
                    return False
        return False

    def forget(self, order_id: Optional[str] = None, userref: Optional[int] = None) -> None:
        """Stop tracking an order the agent finalized another way (a REST
        re-query or an unconfirmed-placement timeout), so a late execution
        entry cannot apply a second terminal event to the same journal row."""
        with self._lock:
            if userref is not None:
                try:
                    key = self._userref_to_order_id.pop(int(userref), None)
                except (TypeError, ValueError):
                    key = None
                if key:
                    self._known_orders.pop(key, None)
            if order_id:
                known = self._known_orders.pop(order_id, None)
                uref = known.get("userref") if isinstance(known, dict) else None
                if isinstance(uref, int):
                    self._userref_to_order_id.pop(uref, None)

    def inject_event(self, entry: Dict[str, Any], *, kind: str = "update") -> None:
        """Test/paper hook: push an execution entry straight into the queue
        without going through the subprocess. Used by paper mode to synthesize
        fill events and by FakeExecutionStream in tests."""
        self._event_queue.put((kind, entry))

    # ───────── consumption ─────────

    # Terminal Kraken order_status values
    _TERMINAL_STATUSES = {"filled", "canceled", "expired", "rejected"}

    def drain_events(self) -> List[Dict[str, Any]]:
        """Called once per tick. Pops every queued WS entry, updates the
        per-order aggregator, and emits one terminal event per order that
        finished this drain. Non-terminal updates (pending_new, new,
        interim partial fills) update internal state silently.

        Returned event shape (flat dict, agent applies directly to journal
        + engine state):

            {
                "order_id":          str,
                "journal_index":     int,
                "engine_ref":        HydraEngine,
                "pre_trade_snapshot": dict,
                "placed_amount":     float,
                "pair":              str,
                "side":              "BUY" | "SELL",
                "state":             "FILLED" | "PARTIALLY_FILLED" |
                                     "CANCELLED_UNFILLED" | "REJECTED",
                "vol_exec":          float,
                "avg_fill_price":    Optional[float],
                "fee_quote":         float,
                "terminal_reason":   Optional[str],
                "exec_ids":          List[str],
                "timestamp":         Optional[str],
            }
        """
        events: List[Dict[str, Any]] = []
        # Prepend any events from restart-gap reconciliation so the agent
        # processes them in the same tick the stream recovered.
        if self._pending_reconciliation:
            events.extend(self._pending_reconciliation)
            self._pending_reconciliation.clear()
        while True:
            try:
                _kind, entry = self._event_queue.get_nowait()
            except queue.Empty:
                break
            term = self._apply_entry(entry)
            if term is not None:
                events.append(term)
        return events

    def _apply_entry(self, entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Fold one WS execution entry into the per-order aggregate. Returns
        a terminal event if the order finalized on this entry, else None."""
        order_id = entry.get("order_id")
        userref = entry.get("order_userref")
        with self._lock:
            known: Optional[dict] = None
            if isinstance(order_id, str) and order_id in self._known_orders:
                known = self._known_orders[order_id]
            elif isinstance(userref, int) and userref in self._userref_to_order_id:
                resolved_id = self._userref_to_order_id[userref]
                known = self._known_orders.get(resolved_id)
                if known is not None:
                    if (
                        resolved_id.startswith(self.PENDING_PREFIX)
                        and isinstance(order_id, str)
                        and order_id
                    ):
                        # First sight of a placement whose response was lost:
                        # adopt the real txid so cancels, restart-gap queries
                        # and the journal can all address it.
                        self._known_orders.pop(resolved_id, None)
                        known["order_id"] = order_id
                        self._known_orders[order_id] = known
                        self._userref_to_order_id[userref] = order_id
                    else:
                        order_id = resolved_id
            if known is None:
                # Not one of ours (snapshot of historical fills, manual trade,
                # or an order that hasn't been register()'d yet due to a race).
                return None

            order_status = entry.get("order_status")

            # Fold trade/fill events into the running totals. Don't gate on
            # exec_type — it's purely labeling (observed "trade" in the v2
            # snapshot). Trust last_qty + last_price to detect a real fill.
            last_qty = entry.get("last_qty")
            last_price = entry.get("last_price")
            # Idempotency guard. `--snap-trades true` means a stream restart
            # REPLAYS fills we have already folded, and `_on_start_reset`
            # deliberately preserves `_known_orders` across restarts so
            # in-flight orders can still be finalized. Without a dedupe those
            # two correct behaviours combine into double-counting: a 0.4 fill
            # replayed after a subprocess restart pushed vol_exec_running to
            # 0.8, so a fully-filled 1.0 order reported 1.4 — classified
            # PARTIALLY_FILLED instead of FILLED (FILL_TOLERANCE is 1e-6),
            # booked MORE inventory than was bought via
            # reconcile_partial_fill, produced a garbage cost-weighted
            # avg_fill_price, and debited roughly double the real fee from
            # engine cash. exec_id is Kraken's per-execution primary key, so
            # membership is the exact test. Entries with no exec_id fall
            # through to the clamp on the terminal path below.
            exec_id = entry.get("exec_id")
            if isinstance(exec_id, str) and exec_id and exec_id in known["exec_ids"]:
                last_qty = None  # already folded — skip accumulation
            if isinstance(last_qty, (int, float)) and last_qty > 0:
                last_qty_f = float(last_qty)
                last_price_f = float(last_price) if isinstance(last_price, (int, float)) else 0.0
                cost_raw = entry.get("cost")
                cost_f = (
                    float(cost_raw)
                    if isinstance(cost_raw, (int, float))
                    else (last_qty_f * last_price_f)
                )
                fees = entry.get("fees") or []
                fee_delta = 0.0
                if isinstance(fees, list):
                    for fee in fees:
                        if isinstance(fee, dict):
                            q = fee.get("qty")
                            if isinstance(q, (int, float)):
                                fee_delta += float(q)
                known["vol_exec_running"] += last_qty_f
                known["cost_running"] += cost_f
                known["fee_running"] += fee_delta
                if isinstance(exec_id, str) and exec_id:
                    known["exec_ids"].append(exec_id)
                else:
                    # No exec_id to dedupe on. Belt-and-braces: a replayed
                    # anonymous fill cannot push the running total above what
                    # we actually placed. Clamping vol_exec (and scaling cost
                    # with it, so avg_fill_price stays a true average) is
                    # strictly safer than over-booking inventory.
                    placed = known.get("placed_amount")
                    if (
                        isinstance(placed, (int, float))
                        and placed > 0
                        and known["vol_exec_running"] > placed
                    ):
                        scale = placed / known["vol_exec_running"]
                        known["cost_running"] *= scale
                        known["fee_running"] *= scale
                        known["vol_exec_running"] = float(placed)

            # Only emit a terminal event once the order reaches a terminal
            # order_status. exec_type alone is not enough — a "trade" exec
            # can be interim on a partially-filled order still open.
            if order_status not in self._TERMINAL_STATUSES:
                return None

            vol_exec = known["vol_exec_running"]
            placed = known["placed_amount"]
            avg_price = (known["cost_running"] / vol_exec) if vol_exec > 0 else None

            if order_status == "filled":
                if _is_fully_filled(vol_exec, placed):
                    state = "FILLED"
                else:
                    state = "PARTIALLY_FILLED"
                terminal_reason: Optional[str] = None
            elif order_status in ("canceled", "expired"):
                reason = entry.get("reason") or order_status
                terminal_reason = str(reason)
                if vol_exec <= 0:
                    state = "CANCELLED_UNFILLED"
                else:
                    state = "PARTIALLY_FILLED"
            elif order_status == "rejected":
                state = "REJECTED"
                terminal_reason = str(entry.get("reason") or "rejected")
            else:
                return None  # unreachable given _TERMINAL_STATUSES guard

            term = {
                "order_id": known["order_id"],
                "userref": known.get("userref"),
                "journal_index": known["journal_index"],
                "engine_ref": known["engine_ref"],
                "pre_trade_snapshot": known["pre_trade_snapshot"],
                "placed_amount": placed,
                "pair": known["pair"],
                "side": known["side"],
                "state": state,
                "vol_exec": vol_exec,
                "avg_fill_price": avg_price,
                "fee_quote": known["fee_running"],
                "terminal_reason": terminal_reason,
                "exec_ids": list(known["exec_ids"]),
                "timestamp": entry.get("timestamp"),
            }

            # Drop from known maps — terminal means done.
            self._known_orders.pop(known["order_id"], None)
            uref = known.get("userref")
            if isinstance(uref, int):
                self._userref_to_order_id.pop(uref, None)
            return term


class FakeExecutionStream(ExecutionStream):
    """Test/harness double: identical interface, no subprocess, no thread.

    Tests push synthetic WS execution entries via `inject_event(...)` and
    then call `drain_events()` to collect terminal events. Used by the
    live harness in mock mode so scenario runs stay fast and hermetic."""

    def __init__(self):
        super().__init__(paper=False)
        # Override so healthy reports True without a subprocess
        self._fake_healthy = True
        self._last_heartbeat = time.monotonic()

    def start(self) -> bool:
        # No-op — tests drive events via inject_event.
        return True

    def stop(self) -> None:
        self._shutdown.set()

    @property
    def healthy(self) -> bool:
        return self._fake_healthy

    def health_status(self) -> Tuple[bool, str]:
        if self._fake_healthy:
            return True, ""
        return False, "fake stream marked unhealthy"

    def ensure_healthy(self) -> Tuple[bool, str]:
        # Tests are deterministic — never auto-restart, just report.
        return self.health_status()

    def set_healthy(self, value: bool) -> None:
        self._fake_healthy = value


class FakeTickerStream(TickerStream):
    """Test double for TickerStream — no subprocess, returns injected data."""

    def __init__(self, pairs, **kw):
        super().__init__(pairs=pairs, paper=True)
        self._healthy = True

    def start(self):
        return True

    def stop(self):
        pass

    @property
    def healthy(self):
        return self._healthy

    def health_status(self):
        return (self._healthy, "fake" if self._healthy else "fake_unhealthy")

    def ensure_healthy(self):
        # Match BaseStream contract: return (healthy, reason) tuple rather
        # than None. Tests are deterministic; never auto-restart.
        return self.health_status()

    def set_healthy(self, h):
        self._healthy = h

    def inject(self, pair, data):
        """Inject ticker data for a pair (bypasses WS symbol mapping)."""
        with self._lock:
            self._latest[pair] = data
