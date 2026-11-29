"""Tests for HydraAgent's in-memory balance history buffer."""

import signal

from hydra_agent import HydraAgent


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
