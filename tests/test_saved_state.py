"""Saved state."""

import io
import json
import os
import signal
from contextlib import redirect_stdout

import hydra_agent
from hydra_agent import PAPER_STATE_DIR, HydraAgent, journal_row_matches_mode, state_dir_for_mode
from hydra_engine import CrossPairCoordinator, HydraEngine

# ── paper state isolation ──
# Paper sessions must never read or write the live state files.


AGENT_DIR = os.path.dirname(os.path.abspath(hydra_agent.__file__))


def test_live_state_dir_is_agent_dir():
    assert state_dir_for_mode(False) == AGENT_DIR


def test_paper_state_dir_is_separate_and_created():
    path = state_dir_for_mode(True)
    assert path == os.path.join(AGENT_DIR, PAPER_STATE_DIR)
    assert os.path.isdir(path)
    assert path != state_dir_for_mode(False)


def test_journal_row_mode_filter():
    live_row = {"intent": {"paper": False}}
    paper_row = {"intent": {"paper": True}}
    legacy_row = {"intent": {"amount": 1.0}}  # predates the flag: live
    assert journal_row_matches_mode(live_row, paper=False)
    assert not journal_row_matches_mode(paper_row, paper=False)
    assert journal_row_matches_mode(legacy_row, paper=False)
    assert journal_row_matches_mode(paper_row, paper=True)
    assert not journal_row_matches_mode(live_row, paper=True)
    assert not journal_row_matches_mode(legacy_row, paper=True)
    assert not journal_row_matches_mode("garbage", paper=False)


def _shell(tmp_path, paper: bool) -> HydraAgent:
    agent = object.__new__(HydraAgent)
    agent.paper = paper
    agent.pairs = ["BTC/USD"]
    agent.triangle = None
    agent._snapshot_dir = str(tmp_path)
    agent.engines = {"BTC/USD": HydraEngine(initial_balance=500.0, asset="BTC/USD")}
    agent.coordinator = CrossPairCoordinator(agent.pairs)
    agent.order_journal = []
    agent._competition_start_balance = None
    agent._portfolio_peak_usd = 0.0
    agent._portfolio_max_drawdown_pct = 0.0
    agent._userref_counter = 0
    return agent


def _snapshot(paper: bool, size: float) -> dict:
    eng = HydraEngine(initial_balance=500.0, asset="BTC/USD")
    eng.position.size = size
    eng.position.avg_entry = 60000.0
    return {
        "version": 1,
        "timestamp": "2026-10-01T00:00:00+00:00",
        "mode": "competition",
        "paper": paper,
        "pairs": ["BTC/USD"],
        "competition_start_balance": 500.0,
        "engines": {"BTC/USD": eng.snapshot_runtime()},
        "coordinator_regime_history": {},
        "order_journal": [],
        "userref_counter": 0,
    }


def test_live_resume_refuses_a_paper_snapshot(tmp_path):
    agent = _shell(tmp_path, paper=False)
    with open(os.path.join(str(tmp_path), "hydra_session_snapshot.json"), "w") as f:
        json.dump(_snapshot(paper=True, size=0.002), f)
    out = io.StringIO()
    with redirect_stdout(out):
        agent._load_snapshot()
    assert "REFUSED" in out.getvalue()
    assert agent.engines["BTC/USD"].position.size == 0.0


def test_live_resume_still_restores_a_live_snapshot(tmp_path):
    agent = _shell(tmp_path, paper=False)
    with open(os.path.join(str(tmp_path), "hydra_session_snapshot.json"), "w") as f:
        json.dump(_snapshot(paper=False, size=0.01), f)
    agent._load_snapshot()
    assert agent.engines["BTC/USD"].position.size == 0.01


def test_live_journal_merge_drops_paper_rows(tmp_path):
    agent = _shell(tmp_path, paper=False)
    agent.ORDER_JOURNAL_CAP = 2000
    rows = [
        {
            "placed_at": "2026-10-01T00:00:01",
            "pair": "BTC/USD",
            "side": "BUY",
            "intent": {"amount": 0.01, "paper": False},
            "order_ref": {"order_id": "OLIVE"},
            "lifecycle": {"state": "FILLED"},
        },
        {
            "placed_at": "2026-10-01T00:00:02",
            "pair": "BTC/USD",
            "side": "BUY",
            "intent": {"amount": 0.002, "paper": True},
            "order_ref": {"order_id": None},
            "lifecycle": {"state": "FILLED"},
        },
    ]
    with open(os.path.join(str(tmp_path), "hydra_order_journal.json"), "w") as f:
        json.dump(rows, f)
    out = io.StringIO()
    with redirect_stdout(out):
        agent._merge_order_journal()
    assert [r["order_ref"]["order_id"] for r in agent.order_journal] == ["OLIVE"]
    assert "dropped 1 paper-mode rows" in out.getvalue()


# ── agent snapshot migration integration ──
# Integration tests for HydraAgent._load_snapshot same-base stable remapping


def _build_core_agent(tmp_path, pairs):
    agent = object.__new__(HydraAgent)
    agent.pairs = list(pairs)
    agent.triangle = None
    agent.candle_interval = 60
    agent._snapshot_dir = str(tmp_path)
    agent.engines = {p: HydraEngine(initial_balance=100.0, asset=p) for p in pairs}
    agent.coordinator = CrossPairCoordinator(pairs)
    agent.order_journal = []
    agent._competition_start_balance = None
    agent._portfolio_peak_usd = 0.0
    agent._portfolio_max_drawdown_pct = 0.0
    agent._userref_counter = 0
    return agent


def test_load_snapshot_corrupt_file_starts_fresh(tmp_path):
    agent = _build_core_agent(tmp_path, ["BTC/USD", "ETH/USD"])
    snap_path = os.path.join(str(tmp_path), "hydra_session_snapshot.json")
    with open(snap_path, "w") as f:
        f.write("not json {{{{")
    agent._load_snapshot()
    for engine in agent.engines.values():
        assert engine.candles == []


def test_load_snapshot_same_base_remap_across_stable_quotes(tmp_path):
    """A previous-session USD snapshot restores BTC/USDC and ETH/USDC engines
    (positions, peak, regime history) by same-base stable remap without
    globally rewriting unrelated USD-only pairs on disk."""
    pairs = ["BTC/USDC", "ETH/USDC", "NIGHT/USD"]
    agent = _build_core_agent(tmp_path, pairs)
    snap_path = os.path.join(str(tmp_path), "hydra_session_snapshot.json")
    snap = {
        "version": 1,
        "timestamp": "2026-08-14T12:00:00Z",
        "pairs": ["BTC/USD", "ETH/USD", "NIGHT/USD"],
        "engines": {
            "BTC/USD": {
                "candles": [
                    {
                        "open": 95000,
                        "high": 95100,
                        "low": 94900,
                        "close": 95050,
                        "volume": 0.5,
                        "timestamp": 1.0,
                    }
                ],
                "trades": [],
                "balance": 13534.0,
                "peak_equity": 14000.0,
                "max_drawdown": 0.03,
                "position": {
                    "asset": "BTC/USD",
                    "size": 0.085,
                    "avg_entry": 94000.0,
                    "unrealized_pnl": 0.0,
                    "realized_pnl": 12.0,
                },
                "win_count": 2,
                "loss_count": 1,
                "halted": False,
            },
            "ETH/USD": {
                "candles": [
                    {
                        "open": 3200,
                        "high": 3210,
                        "low": 3190,
                        "close": 3205,
                        "volume": 2.0,
                        "timestamp": 1.0,
                    }
                ],
                "trades": [],
                "balance": 13534.0,
                "win_count": 0,
                "loss_count": 0,
            },
            "NIGHT/USD": {
                "candles": [
                    {
                        "open": 40,
                        "high": 41,
                        "low": 39,
                        "close": 40.5,
                        "volume": 10.0,
                        "timestamp": 1.0,
                    }
                ],
                "trades": [],
                "win_count": 0,
                "loss_count": 0,
            },
        },
        "coordinator_regime_history": {
            "BTC/USD": ["TREND_UP"],
            "ETH/USD": ["RANGING"],
            "NIGHT/USD": ["VOLATILE"],
        },
        "order_journal": [
            {"pair": "BTC/USD", "side": "BUY", "lifecycle": {"state": "FILLED"}},
        ],
        "portfolio_drawdown": {"peak_usd": 28000.0, "max_pct": 0.03},
    }
    with open(snap_path, "w") as f:
        json.dump(snap, f)

    agent._load_snapshot()

    btc = agent.engines["BTC/USDC"]
    assert len(btc.candles) == 1
    assert btc.candles[0].close == 95050
    assert btc.balance == 13534.0
    assert btc.peak_equity == 14000.0
    assert btc.position.size == 0.085
    assert btc.position.avg_entry == 94000.0
    assert btc.position.asset == "BTC/USDC"
    eth = agent.engines["ETH/USDC"]
    assert len(eth.candles) == 1
    assert eth.candles[0].close == 3205
    night = agent.engines["NIGHT/USD"]
    assert len(night.candles) == 1
    assert night.candles[0].close == 40.5
    assert agent.coordinator.regime_history["BTC/USDC"] == ["TREND_UP"]
    assert agent.coordinator.regime_history["ETH/USDC"] == ["RANGING"]
    assert agent.coordinator.regime_history["NIGHT/USD"] == ["VOLATILE"]
    # Journal stays on the market it actually traded.
    assert agent.order_journal[0]["pair"] == "BTC/USD"
    # Disk is not globally rewritten.
    on_disk = json.loads(open(snap_path).read())
    assert "NIGHT/USD" in on_disk["engines"]
    assert "NIGHT/USDC" not in on_disk["engines"]


def test_balance_history_appends_each_tick_and_bounds_at_720(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDRA_NO_DOTENV", "1")
    monkeypatch.setenv("HYDRA_COMPANION_DISABLED", "1")
    monkeypatch.setenv("HYDRA_BACKTEST_DISABLED", "1")
    monkeypatch.setenv("HYDRA_TAPE_CAPTURE", "0")
    monkeypatch.setenv("HYDRA_QUANT_INDICATORS_DISABLED", "1")
    monkeypatch.setenv("HYDRA_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("HYDRA_STATE_MODE", "paper")
    monkeypatch.setattr(signal, "signal", lambda *_a, **_kw: None)

    agent = HydraAgent(
        pairs=["BTC/USD"],
        initial_balance=1000.0,
        interval_seconds=1,
        duration_seconds=1,
        ws_port=18771,
        demo=True,
    )
    assert agent._balance_history.maxlen == 720

    agent._record_balance_sample(ts=100.0, balance=1000.0)
    agent._record_balance_sample(ts=160.0, balance=1005.0)
    assert list(agent._balance_history) == [(100.0, 1000.0), (160.0, 1005.0)]

    # Fill past cap to verify deque bounds eviction
    for i in range(720):
        agent._record_balance_sample(ts=200.0 + i * 60, balance=1100.0 + i)
    assert len(agent._balance_history) == 720
    # Original samples (1000.0, 1005.0) evicted
    assert agent._balance_history[0][1] == 1100.0
    assert agent._balance_history[-1][1] == 1819.0
