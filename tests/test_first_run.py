"""Regression tests for the v2.35.2 first-run and Lab fixes.

From the 2026-11-28 end-to-end audit:

- M7  paper/live check kraken-cli at boot and exit with a fix-it message;
      a version other than the pin warns, never refuses.
- L1  the dashboard state carries the detected CLI version.
- M6  a demo engine tells the dashboard so it skips the key nag.
- M4  scheduler nudge prompts never reach the chat transcript.
- M8  every Lab slider step can reach the parameter's default.
- L11 the library CLIs answer --help and write nothing.
"""

import os
import pathlib
import subprocess
import sys
import tempfile
from unittest import mock

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import hydra_kraken_cli  # noqa: E402
from hydra_kraken_cli import KRAKEN_CLI_PINNED, KrakenCLI  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_detected_version():
    saved = KrakenCLI.detected_version
    yield
    KrakenCLI.detected_version = saved


class TestKrakenCliPreflight:
    def test_missing_cli_fails_with_install_or_demo_hint(self, monkeypatch):
        monkeypatch.setattr(
            KrakenCLI, "_version_output", staticmethod(lambda timeout=5: (False, ""))
        )
        monkeypatch.setattr(hydra_kraken_cli.time, "sleep", lambda s: None)
        monkeypatch.setattr(hydra_kraken_cli.hydra_platform, "uses_wsl", lambda host=None: False)
        out = KrakenCLI.preflight()
        assert out["ok"] is False
        assert "PATH" in out["message"] and "--demo" in out["message"]
        assert KRAKEN_CLI_PINNED in out["message"]
        assert KrakenCLI.detected_version is None

    def test_windows_message_names_the_wsl_distro(self, monkeypatch):
        monkeypatch.setattr(
            KrakenCLI, "_version_output", staticmethod(lambda timeout=5: (False, ""))
        )
        monkeypatch.setattr(hydra_kraken_cli.time, "sleep", lambda s: None)
        monkeypatch.setattr(hydra_kraken_cli.hydra_platform, "uses_wsl", lambda host=None: True)
        out = KrakenCLI.preflight()
        assert out["ok"] is False
        assert hydra_kraken_cli.WSL_DISTRO in out["message"]
        assert "HYDRA_WSL_DISTRO" in out["message"]

    def test_retries_once_for_a_cold_wsl_start(self, monkeypatch):
        answers = iter([(False, ""), (True, "kraken 0.4.1")])
        monkeypatch.setattr(
            KrakenCLI, "_version_output", staticmethod(lambda timeout=5: next(answers))
        )
        monkeypatch.setattr(hydra_kraken_cli.time, "sleep", lambda s: None)
        out = KrakenCLI.preflight()
        assert out["ok"] and out["matches_pin"] and out["version"] == "0.4.1"
        assert KrakenCLI.detected_version == "0.4.1"

    def test_other_version_warns_but_passes(self, monkeypatch):
        monkeypatch.setattr(
            KrakenCLI, "_version_output", staticmethod(lambda timeout=5: (True, "kraken v0.5.1"))
        )
        out = KrakenCLI.preflight()
        assert out["ok"] is True
        assert out["matches_pin"] is False
        assert out["version"] == "0.5.1"
        assert "tested against" in out["message"]

    def test_a_working_cli_with_odd_output_is_never_refused(self, monkeypatch):
        """A format change after an upgrade must not stop the watchdog for good."""
        monkeypatch.setattr(
            KrakenCLI, "_version_output", staticmethod(lambda timeout=5: (True, "dev-build"))
        )
        out = KrakenCLI.preflight()
        assert out["ok"] is True and out["matches_pin"] is False
        assert out["version"] == "unparsed"
        monkeypatch.setattr(
            KrakenCLI, "_version_output", staticmethod(lambda timeout=5: (True, "0.4.1"))
        )
        assert KrakenCLI.preflight()["matches_pin"] is True
        monkeypatch.setattr(
            KrakenCLI, "_version_output", staticmethod(lambda timeout=5: (True, ""))
        )
        assert KrakenCLI.preflight()["ok"] is True

    def test_probe_reads_exit_status(self, monkeypatch):
        class R:
            def __init__(self, code, out):
                self.returncode, self.stdout = code, out

        monkeypatch.setattr(hydra_kraken_cli.hydra_platform, "uses_wsl", lambda host=None: False)
        monkeypatch.setattr(
            hydra_kraken_cli.subprocess, "run", lambda *a, **k: R(0, "kraken 0.4.1\n")
        )
        assert KrakenCLI._version_output() == (True, "kraken 0.4.1")
        assert KrakenCLI.version() == "0.4.1"
        monkeypatch.setattr(hydra_kraken_cli.subprocess, "run", lambda *a, **k: R(127, ""))
        assert KrakenCLI._version_output() == (False, "")

        def missing(*a, **k):
            raise FileNotFoundError("kraken")

        monkeypatch.setattr(hydra_kraken_cli.subprocess, "run", missing)
        assert KrakenCLI._version_output() == (False, "")
        assert KrakenCLI.version() == "unknown"

    def test_agent_exits_before_binding_when_cli_missing(self, monkeypatch):
        import hydra_agent

        monkeypatch.setattr(
            hydra_agent.KrakenCLI,
            "preflight",
            classmethod(lambda cls: {"ok": False, "message": "kraken-cli was not found"}),
        )
        bound = []
        monkeypatch.setattr(hydra_agent, "DashboardBroadcaster", lambda *a, **k: bound.append(1))
        monkeypatch.setattr(sys, "argv", ["hydra_agent.py", "--paper"])
        with pytest.raises(SystemExit) as exc:
            hydra_agent.main()
        assert exc.value.code == 2
        assert bound == []

    def test_demo_skips_the_preflight(self, monkeypatch):
        import hydra_agent

        def boom(cls):
            raise AssertionError("demo must not look for kraken-cli")

        monkeypatch.setattr(hydra_agent.KrakenCLI, "preflight", classmethod(boom))

        class Stop(Exception):
            pass

        def stop(*a, **k):
            raise Stop

        monkeypatch.setattr(hydra_agent, "DashboardBroadcaster", stop)
        monkeypatch.setattr(sys, "argv", ["hydra_agent.py", "--demo"])
        with pytest.raises(Stop):
            hydra_agent.main()


def test_engine_mode_reaches_the_login_ack():
    import hydra_ws_server

    b = hydra_ws_server.DashboardBroadcaster.__new__(hydra_ws_server.DashboardBroadcaster)
    b.host_mode = "demo"
    with mock.patch.object(hydra_ws_server.hydra_auth, "kraken_key_status", return_value="missing"):
        ack = b._login_ok({"id": 1, "username": "op", "role": "admin"})
    assert ack["engine_mode"] == "demo"
    assert ack["keys_status"] == "missing"


class TestNudgePromptsStayHidden:
    @pytest.fixture
    def comp(self, monkeypatch, tmp_path):
        import hydra_companions.companion as comp_mod
        import hydra_companions.config as cfg
        from hydra_companions.compiler import load_all_souls
        from hydra_companions.intent_classifier import IntentClassifier
        from hydra_companions.providers import ProviderResponse
        from hydra_companions.router import Router

        monkeypatch.setattr(cfg, "TRANSCRIPTS_DIR", tmp_path)
        monkeypatch.setattr(comp_mod, "TRANSCRIPTS_DIR", tmp_path)
        seen = []

        class Provider:
            def call(self, **kw):
                seen.append(kw)
                return ProviderResponse(
                    text="noted.",
                    tokens_in=1,
                    tokens_out=1,
                    cost_usd=0,
                    model_id="fake",
                    provider="fake",
                )

        class BC:
            latest_state = {}

            def broadcast_message(self, t, p):
                pass

        class Agent:
            broadcaster = BC()

        c = comp_mod.Companion(
            soul=load_all_souls()["apex"],
            agent=Agent(),
            router=Router(),
            classifier=IntentClassifier(),
            provider=Provider(),
            user_id="test",
        )
        c._seen = seen
        return c

    def test_nudge_is_journaled_hidden_and_replayed_as_user(self, comp):
        from hydra_companions.companion import NUDGE_ROLE, visible_tail

        comp.respond("hi there")
        comp.respond(
            "system: volunteer a brief proactive market observation. x",
            prompt_role=NUDGE_ROLE,
        )
        comp.respond("and now?")
        roles = [t["role"] for t in comp.transcript]
        assert roles == ["user", "assistant", NUDGE_ROLE, "assistant", "user", "assistant"]
        shown = visible_tail(comp.transcript)
        assert all("system: volunteer" not in t["content"] for t in shown)
        assert [t["role"] for t in shown] == ["user", "assistant", "assistant", "user", "assistant"]
        # The model still sees the instruction as the user turn it answered.
        last_call = comp._seen[-1]
        msgs = last_call.get("messages") or []
        assert any(
            m["role"] == "user" and m["content"].startswith("system: volunteer") for m in msgs
        )

    def test_legacy_transcripts_hide_old_nudge_lines(self):
        from hydra_companions.companion import visible_tail

        legacy = [
            {"role": "user", "content": "system: volunteer a brief proactive market observation."},
            {"role": "assistant", "content": "BTC flipped."},
            {"role": "user", "content": "thanks"},
        ]
        assert [t["content"] for t in visible_tail(legacy)] == ["BTC flipped.", "thanks"]


def test_every_lab_slider_reaches_its_default():
    from hydra_backtest_server import lab_slider_step
    from hydra_tuner import DEFAULT_PARAMS, PARAM_BOUNDS

    for name, (lo, hi) in PARAM_BOUNDS.items():
        step = lab_slider_step(lo, hi)
        assert 0 < step <= (hi - lo) / 10, name
        n = (DEFAULT_PARAMS[name] - lo) / step
        assert abs(n - round(n)) < 1e-6, (name, step)
    assert lab_slider_step(1.2, 3.0) == 0.01
    assert lab_slider_step(1.0, 1.0) == 0.01


@pytest.mark.parametrize(
    "script", ["hydra_walk_forward.py", "hydra_tuner.py", "hydra_backtest_tool.py"]
)
def test_cli_help_prints_usage_and_writes_nothing(script):
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        r = subprocess.run(
            [sys.executable, str(ROOT / script), "--help"],
            cwd=tmp,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert r.returncode == 0, r.stderr
        assert "usage:" in r.stdout
        assert os.listdir(tmp) == []


def test_companion_shows_a_connect_hint_not_a_raw_exception():
    from hydra_companions.companion import provider_error_message

    msg = provider_error_message("xai", "RuntimeError: XAI_API_KEY not set")
    assert "RuntimeError" not in msg
    assert "XAI_API_KEY" in msg and ".env" in msg
    other = provider_error_message("anthropic", "APIConnectionError: timeout")
    assert "APIConnectionError" not in other and "Anthropic" in other


def test_books_total_is_rounded_once():
    """L3: $100 split three ways is $100.00, not 3 x $33.33."""
    from hydra_agent import _round_or_none

    assert _round_or_none(100 / 3 * 3, 2) == 100.0
    assert _round_or_none(None, 2) is None
    assert _round_or_none(float("nan"), 2) is None
    assert _round_or_none(float("inf"), 2) is None
    assert _round_or_none("12.346", 2) == 12.35
