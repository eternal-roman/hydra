"""History."""

import io
import sqlite3
import time
import zipfile

from hydra_backtest import BacktestConfig, SqliteSource, make_candle_source
from hydra_history_store import SCHEMA_VERSION, CandleRow, HistoryStore
from hydra_tape_capture import TapeCapture
from tools.bootstrap_history import bootstrap_zip
from tools.refresh_history import fill_gaps_for_pair, refresh_pair

# ── history store ──


def test_archive_tier_immutable(tmp_path):
    """tape/rest writes must NOT overwrite kraken_archive rows."""
    store = HistoryStore(str(tmp_path / "h.sqlite"))
    archive_row = CandleRow(
        pair="BTC/USD",
        grain_sec=3600,
        ts=1_700_000_000,
        open=10.0,
        high=11.0,
        low=9.0,
        close=10.5,
        volume=100.0,
        source="kraken_archive",
    )
    store.upsert_candles([archive_row])
    tape_row = CandleRow(
        pair="BTC/USD",
        grain_sec=3600,
        ts=1_700_000_000,
        open=99.0,
        high=99.0,
        low=99.0,
        close=99.0,
        volume=99.0,
        source="tape",
    )
    store.upsert_candles([tape_row])
    [got] = list(store.fetch("BTC/USD", 3600, 1_700_000_000, 1_700_000_000))
    assert got.close == 10.5  # archive preserved


def test_rest_overwrites_tape(tmp_path):
    """kraken_rest is more authoritative than tape for trailing window."""
    store = HistoryStore(str(tmp_path / "h.sqlite"))
    tape_row = CandleRow(
        pair="BTC/USD",
        grain_sec=3600,
        ts=1_700_000_000,
        open=1.0,
        high=1.0,
        low=1.0,
        close=1.0,
        volume=1.0,
        source="tape",
    )
    store.upsert_candles([tape_row])
    rest_row = CandleRow(
        pair="BTC/USD",
        grain_sec=3600,
        ts=1_700_000_000,
        open=2.0,
        high=2.0,
        low=2.0,
        close=2.0,
        volume=2.0,
        source="kraken_rest",
    )
    store.upsert_candles([rest_row])
    [got] = list(store.fetch("BTC/USD", 3600, 1_700_000_000, 1_700_000_000))
    assert got.close == 2.0


def test_coverage_with_gap(tmp_path):
    store = HistoryStore(str(tmp_path / "h.sqlite"))
    rows = [
        CandleRow("BTC/USD", 3600, 1_700_000_000 + i * 3600, 10, 11, 9, 10, 1, "kraken_archive")
        for i in range(3)  # ts +0, +3600, +7200
    ]
    # Skip a candle at +10800, write +14400
    rows.append(
        CandleRow("BTC/USD", 3600, 1_700_000_000 + 4 * 3600, 10, 11, 9, 10, 1, "kraken_archive")
    )
    store.upsert_candles(rows)
    cov = store.coverage("BTC/USD", 3600)
    assert cov.candle_count == 4
    assert cov.gap_count == 1
    assert cov.max_gap_sec == 7200


# ── history store migrations ──


def test_existing_db_with_mismatched_schema_version_raises(tmp_path):
    """Opening a DB tagged with a mismatched schema_version fails loudly
    rather than silently corrupting data."""
    db = tmp_path / "h.sqlite"
    with sqlite3.connect(str(db)) as conn:
        conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES('schema_version', '0')")
        conn.commit()
    try:
        HistoryStore(str(db))
    except RuntimeError as e:
        assert "schema_version=0" in str(e)
        return
    raise AssertionError("expected RuntimeError")


# ── backtest sqlite source ──
# Tests for SqliteSource and the 'sqlite' branch of make_candle_source.


def test_factory_default_is_sqlite(tmp_path):
    HistoryStore(str(tmp_path / "h.sqlite"))
    cfg = BacktestConfig(
        name="t",
        pairs=("BTC/USD",),
        data_source="sqlite",
        data_source_params_json='{"db_path": "'
        + str(tmp_path / "h.sqlite").replace("\\", "\\\\")
        + '", "grain_sec": 3600, "start_ts": 0, "end_ts": 9999999999}',
    )
    src = make_candle_source(cfg)
    assert isinstance(src, SqliteSource)


# ── tape capture ──


def test_capture_writes_closed_candle(tmp_path):
    store = HistoryStore(str(tmp_path / "h.sqlite"))
    cap = TapeCapture(store, queue_max=8)
    cap.start()
    try:
        cap.on_candle(
            "BTC/USD",
            {
                "open": 1,
                "high": 2,
                "low": 1,
                "close": 1.5,
                "volume": 10,
                "interval_begin": "2024-01-01T00:00:00.000Z",
                "interval": 60,
            },
        )
        cap.flush(timeout=2.0)
    finally:
        cap.stop()
    rows = list(store.fetch("BTC/USD", 3600, 0, 9_999_999_999))
    assert len(rows) == 1
    assert rows[0].source == "tape"


def test_capture_drops_when_queue_full(tmp_path):
    store = HistoryStore(str(tmp_path / "h.sqlite"))
    cap = TapeCapture(store, queue_max=1)
    # Don't start the worker — queue can't drain. Both calls must NOT raise.
    cap.on_candle(
        "BTC/USD", {"close": 1, "interval_begin": "2024-01-01T00:00:00.000Z", "interval": 60}
    )
    cap.on_candle(
        "BTC/USD", {"close": 2, "interval_begin": "2024-01-01T00:01:00.000Z", "interval": 60}
    )
    assert cap.dropped >= 1


# ── bootstrap history ──
# Tests for tools.bootstrap_history — Kraken trade archive → 1h OHLC candles.


def _make_fixture_zip(path, pair_filename, trades):
    """Build a Kraken-archive-shaped zip with one pair file."""
    buf = io.StringIO()
    for ts, price, vol in trades:
        buf.write(f"{ts},{price},{vol}\n")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"TimeAndSales_Combined/{pair_filename}", buf.getvalue())


def test_bootstrap_rolls_trades_to_1h_candles(tmp_path):
    z = tmp_path / "k.zip"
    # Two 1h buckets: [00:00, 01:00) gets 3 trades; [01:00, 02:00) gets 2.
    # Timestamps are aligned to 1h bucket boundaries (grain=3600).
    # base_a = 1699999200 (hour boundary), base_b = base_a + 3600 = 1700002800.
    # Bucket A gets 3 trades; bucket B gets 2 trades.
    _make_fixture_zip(
        z,
        "XBTUSD.csv",
        [
            (1_699_999_200, 10.0, 1.0),  # bucket A open
            (1_700_000_200, 12.0, 1.0),  # bucket A high
            (1_700_002_200, 9.0, 1.0),  # bucket A low+close
            (1_700_002_900, 11.0, 1.0),  # bucket B open
            (1_700_006_000, 13.0, 2.0),  # bucket B high+close
        ],
    )
    db = tmp_path / "h.sqlite"
    bootstrap_zip(str(z), str(db), pairs=["XBTUSD"], grain_sec=3600)
    store = HistoryStore(str(db))
    rows = list(store.fetch("BTC/USD", 3600, 0, 9_999_999_999))
    assert len(rows) == 2
    a, b = rows
    # bucket A: open=10, high=12, low=9, close=9, vol=3
    assert (a.open, a.high, a.low, a.close, a.volume) == (10.0, 12.0, 9.0, 9.0, 3.0)
    # bucket B: open=11, high=13, low=11, close=13, vol=3
    assert (b.open, b.high, b.low, b.close, b.volume) == (11.0, 13.0, 11.0, 13.0, 3.0)
    assert a.source == "kraken_archive"


# ── refresh history ──


class _StubCli:
    def __init__(self, rows):
        self._rows = rows

    def ohlc(self, pair, interval=60):
        return self._rows


def test_refresh_skips_forming_candle(tmp_path):
    """Kraken's last OHLC row is the still-forming candle; upserting it
    freezes a partial row under the tier policy (trade-tape audit found
    frozen rows with volume ~10x low). Only completed candles may land."""
    store = HistoryStore(str(tmp_path / "h.sqlite"))
    now = int(time.time())
    complete_ts = (now // 3600 - 1) * 3600  # last fully closed hour
    forming_ts = (now // 3600) * 3600  # current, still-forming hour
    cli = _StubCli(
        [
            {
                "timestamp": complete_ts,
                "open": 10,
                "high": 11,
                "low": 9,
                "close": 10.5,
                "volume": 5.0,
            },
            {
                "timestamp": forming_ts,
                "open": 10.5,
                "high": 10.6,
                "low": 10.4,
                "close": 10.55,
                "volume": 0.3,
            },
        ]
    )
    n = refresh_pair(store, "BTC/USD", grain_sec=3600, cli=cli)
    assert n == 1
    rows = list(store.fetch("BTC/USD", 3600, 0, 9_999_999_999))
    assert [r.ts for r in rows] == [complete_ts]


def test_fill_gaps_skips_forming_candle(tmp_path):
    """Same forming-candle rule on the gap-fill paging path."""
    store = HistoryStore(str(tmp_path / "h.sqlite"))
    now = int(time.time())
    seed_ts = (now // 3600 - 3) * 3600
    store.upsert_candles([CandleRow("BTC/USD", 3600, seed_ts, 1, 1, 1, 1, 1, "kraken_rest")])

    class _FormingStubCli:
        calls = 0

        def ohlc_paged(self, pair, interval=60, since=0):
            self.calls += 1
            if self.calls > 1:
                return [], 0
            forming = (int(time.time()) // 3600) * 3600
            return (
                [
                    {
                        "timestamp": forming - 3600,
                        "open": 1,
                        "high": 1,
                        "low": 1,
                        "close": 2.0,
                        "volume": 1.0,
                    },
                    {
                        "timestamp": forming,
                        "open": 1,
                        "high": 1,
                        "low": 1,
                        "close": 3.0,
                        "volume": 0.1,
                    },
                ],
                forming,
            )

    n = fill_gaps_for_pair(store, "BTC/USD", 3600, cli=_FormingStubCli(), sleep_sec=0)
    assert n == 1
    stored_ts = [r.ts for r in store.fetch("BTC/USD", 3600, 0, 9_999_999_999)]
    assert (int(time.time()) // 3600) * 3600 not in stored_ts


def test_sqlite_source_yields_in_window(tmp_path):
    store = HistoryStore(str(tmp_path / "h.sqlite"))
    rows = [
        CandleRow("BTC/USD", 3600, 1_700_000_000 + i * 3600, 10, 11, 9, 10, 1, "kraken_archive")
        for i in range(5)
    ]
    store.upsert_candles(rows)
    src = SqliteSource(
        db_path=str(tmp_path / "h.sqlite"),
        grain_sec=3600,
        start_ts=1_700_000_000 + 1 * 3600,
        end_ts=1_700_000_000 + 3 * 3600,
    )
    candles = list(src.iter_candles("BTC/USD"))
    assert len(candles) == 3


def test_schema_version_recorded(tmp_path):
    db = tmp_path / "h.sqlite"
    HistoryStore(str(db))
    with sqlite3.connect(str(db)) as conn:
        v = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    assert v is not None
    assert int(v[0]) == SCHEMA_VERSION
