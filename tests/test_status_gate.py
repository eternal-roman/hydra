"""
HYDRA Status Gate Test Suite
Validates HydraAgent._check_exchange_status_gate(): skips during Kraken
maintenance/cancel_only, runs during online/post_only, degrades gracefully on
API errors, skips queries in paper mode, and logs transitions once per change.
"""

import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from hydra_agent import HydraAgent
from hydra_kraken_cli import KrakenCLI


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
    def test_tick_runs_when_online(self):
        agent = _make_agent(paper=False)
        orig, rec = _stub_system_status({"status": "online", "timestamp": "..."})
        try:
            skip, _ = _run_gate(agent)
            assert not skip, "should NOT skip when status is online"
            assert agent._last_kraken_status == "online"
            assert rec.calls == 1
        finally:
            _restore(orig)

    def test_tick_runs_when_post_only(self):
        agent = _make_agent(paper=False)
        orig, _ = _stub_system_status({"status": "post_only", "timestamp": "..."})
        try:
            skip, _ = _run_gate(agent)
            assert not skip, "should NOT skip when status is post_only (we use post-only orders)"
            assert agent._last_kraken_status == "post_only"
        finally:
            _restore(orig)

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

    def test_degradation_on_non_dict_response(self):
        """Non-dict response should degrade to online."""
        agent = _make_agent(paper=False)
        orig, _ = _stub_system_status("not a dict")
        try:
            skip, _ = _run_gate(agent)
            assert not skip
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

    def test_repeated_maintenance_logs_once(self):
        """Multiple maintenance ticks should only log the first transition."""
        agent = _make_agent(paper=False)
        orig, _ = _stub_system_status({"status": "maintenance"})
        try:
            _, log1 = _run_gate(agent)
            assert "skipping tick" in log1, "first maintenance tick should log"

            _, log2 = _run_gate(agent)
            assert log2 == "", "subsequent maintenance ticks should NOT re-log"
        finally:
            _restore(orig)

    def test_repeated_online_does_not_log(self):
        """Multiple online ticks should produce no log output."""
        agent = _make_agent(paper=False)
        orig, _ = _stub_system_status({"status": "online"})
        try:
            _, log1 = _run_gate(agent)
            assert log1 == ""
            _, log2 = _run_gate(agent)
            assert log2 == ""
        finally:
            _restore(orig)

    def test_full_cycle_online_maintenance_online(self):
        """Full cycle: online -> maintenance -> maintenance -> online."""
        agent = _make_agent(paper=False)

        orig, _ = _stub_system_status({"status": "online"})
        try:
            skip, log = _run_gate(agent)
            assert not skip and log == ""
        finally:
            _restore(orig)

        orig, _ = _stub_system_status({"status": "maintenance"})
        try:
            skip, log = _run_gate(agent)
            assert skip and "skipping tick" in log
        finally:
            _restore(orig)

        orig, _ = _stub_system_status({"status": "maintenance"})
        try:
            skip, log = _run_gate(agent)
            assert skip and log == ""
        finally:
            _restore(orig)

        orig, _ = _stub_system_status({"status": "online"})
        try:
            skip, log = _run_gate(agent)
            assert not skip and "back online" in log
        finally:
            _restore(orig)
