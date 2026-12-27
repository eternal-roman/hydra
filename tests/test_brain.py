"""Brain."""

from __future__ import annotations

import json
import os
import unittest
from dataclasses import dataclass, field
from typing import Any, Dict, List
from unittest import mock
from unittest.mock import MagicMock

import pytest

import hydra_brain
from hydra_agent import HydraAgent, merge_llm_verdict
from hydra_brain import TAX_FRICTION_FLOOR_USD, BrainDecision, HydraBrain
from hydra_engine import HydraEngine

# ── brain free execution ──
# Deterministic-only deployments must still place orders.


def _agent(port: int) -> HydraAgent:
    agent = HydraAgent(
        pairs=["BTC/USD"],
        initial_balance=1000.0,
        interval_seconds=1,
        duration_seconds=1,
        ws_port=port,
        demo=True,
    )
    # Explicit: a deployment with no API keys configured.
    agent.brain = None
    return agent


def _force_signal(agent: HydraAgent, action: str) -> None:
    """Make every engine tick emit `action` with executable confidence."""
    real_tick = {}
    for pair, engine in agent.engines.items():
        real_tick[pair] = engine.tick

        def patched(*a, _pair=pair, _real=real_tick[pair], **kw):
            state = _real(*a, **kw)
            if state:
                state["strategy"] = "MOMENTUM"  # not a daily-trend decision
                state["signal"] = {
                    "action": action,
                    "confidence": 0.95,
                    "reason": "forced by test",
                    "strategy": "MOMENTUM",
                }
            return state

        engine.tick = patched


@pytest.mark.parametrize("action", ["BUY", "SELL"])
def test_actionable_signal_executes_without_brain(action):
    """An actionable signal must reach execute_signal when brain is None."""
    agent = _agent(port=18781 if action == "BUY" else 18782)
    _force_signal(agent, action)

    calls = []
    engine = agent.engines["BTC/USD"]
    real_execute = engine.execute_signal

    # The agent calls this with keyword arguments, so stay signature-agnostic.
    def spy(*a, **kw):
        calls.append(kw.get("action") if "action" in kw else (a[0] if a else None))
        return real_execute(*a, **kw)

    engine.execute_signal = spy

    with mock.patch.object(agent, "_save_snapshot"):
        agent.run()

    assert calls, (
        f"brain-free agent never called execute_signal for a {action} signal "
        f"— Phase 2.5 skipped the pair, so no order would be placed"
    )
    assert action in calls


def test_guardrails_still_run_without_brain():
    """The brain-free path must still evaluate the deterministic rules."""
    agent = _agent(port=18783)
    _force_signal(agent, "BUY")

    seen = []
    real_guardrails = agent._apply_quant_guardrails

    def spy(pair, state):
        seen.append(pair)
        return real_guardrails(pair, state)

    agent._apply_quant_guardrails = spy

    with mock.patch.object(agent, "_save_snapshot"):
        agent.run()

    assert seen, "deterministic guardrails did not run on the brain-free path"


def _print_state(ai=None, action="HOLD"):
    state = {
        "signal": {"action": action, "confidence": 0.72, "reason": "test"},
        "portfolio": {"equity": 1000.0, "pnl_pct": 0.1, "max_drawdown_pct": 1.2},
        "position": {"size": 0.0, "avg_entry": 0.0, "unrealized_pnl": 0.0},
        "price": 68000.0,
        "regime": "RANGING",
        "strategy": "MEAN_REVERSION",
    }
    if ai is not None:
        state["ai_decision"] = ai
    return state


def test_rules_only_payload_includes_final_signal(monkeypatch):
    """Brain-free guardrails must stamp final_signal (dashboard pill + print)."""
    monkeypatch.delenv("HYDRA_QUANT_INDICATORS_DISABLED", raising=False)
    from hydra_engine import HydraEngine

    agent = HydraAgent.__new__(HydraAgent)
    agent.brain = None
    agent.engines = {"BTC/USD": HydraEngine(initial_balance=1000, asset="BTC/USD")}
    state = {
        "signal": {"action": "BUY", "confidence": 0.8, "reason": "momentum"},
        "price": 100.0,
        "position": {"size": 0.0, "avg_entry": 0.0},
        "quant_indicators": {
            "funding_bps_8h": 5.0,
            "oi_price_regime": "neutral",
            "cvd_divergence_sigma": 0.1,
            "basis_apr_pct": 5.0,
            "staleness_s": 10.0,
        },
    }
    agent._apply_quant_guardrails("BTC/USD", state)
    ai = state["ai_decision"]
    assert ai["action"] == "RULES_ONLY"
    assert ai["final_signal"] == state["signal"]["action"]
    assert ai.get("summary") or ai.get("combined_summary")


def test_print_tick_status_rules_only_does_not_raise(capsys):
    """RULES_ONLY (and legacy missing keys) must not KeyError in tick print."""
    agent = HydraAgent.__new__(HydraAgent)

    agent._print_tick_status(
        "BTC/USD",
        _print_state(
            {
                "action": "RULES_ONLY",
                "final_signal": "HOLD",
                "combined_summary": "Deterministic guardrails only — no LLM configured.",
                "brain_available": False,
            }
        ),
    )
    out = capsys.readouterr().out
    assert "RULES_ONLY" in out
    assert "HOLD" in out
    assert "Deterministic guardrails" in out

    # Pre-fix payload: no final_signal / summary / fallback.
    agent._print_tick_status(
        "BTC/USD",
        _print_state(
            {
                "action": "RULES_ONLY",
                "combined_summary": "legacy rules-only payload",
            }
        ),
    )
    out2 = capsys.readouterr().out
    assert "RULES_ONLY" in out2
    assert "legacy rules-only" in out2

    # Completely sparse cached decision.
    agent._print_tick_status("ETH/USD", _print_state({}))
    capsys.readouterr()  # must not raise


# ── brain heartbeat advisory ──
# Brain prompt advisory: the heartbeat is advisory only.


def test_format_heartbeat_no_opinion_not_half():
    state = {
        "quant_indicators": {
            "funding_bps_8h": 1.0,
            "oi_delta_1h_pct": 0.0,
            "oi_price_regime": "neutral",
            "basis_apr_pct": 1.0,
            "cvd_divergence_sigma": 0.0,
            "staleness_s": 1.0,
            "heartbeat": {"status": "no_opinion", "why": "stale", "p_up": None},
        }
    }
    block = HydraBrain._format_quant_indicators(state)
    assert "no_opinion" in block
    assert "do not invent p_up=0.5" in block
    assert "p_up=0.5" not in block.replace("do not invent p_up=0.5", "")


def test_format_flow_gate_fail_flag():
    state = {
        "quant_indicators": {
            "derivatives_covered": False,
            "cvd_divergence_sigma": 0.0,
            "heartbeat": {
                "status": "ok",
                "p_up": 0.9,
                "flow_gate_fail": True,
            },
        }
    }
    block = HydraBrain._format_quant_indicators(state)
    assert "flow_gate_fail=true" in block


# ── brain model effort ──
# Brain pins: Opus 5.5 at max effort, Grok 4.7 at xhigh.


class _Block:
    type = "text"
    text = '{"decision":"HOLD"}'


class _Usage:
    input_tokens = 4
    output_tokens = 5
    prompt_tokens = 4
    completion_tokens = 5


class _AnthMsg:
    content = [_Block()]
    usage = _Usage()
    stop_reason = "end_turn"


class _Choice:
    class message:
        content = "ok"

    finish_reason = "stop"


class _XResp:
    choices = [_Choice()]
    usage = _Usage()


class _Messages:
    def __init__(self):
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return _AnthMsg()


class _Completions:
    def __init__(self):
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return _XResp()


class _Chat:
    def __init__(self):
        self.completions = _Completions()


class _Client:
    def __init__(self):
        self.messages = _Messages()
        self.chat = _Chat()


def test_grok_trading_call_uses_xhigh():
    brain = hydra_brain.HydraBrain.__new__(hydra_brain.HydraBrain)
    client = _Client()
    brain._call_llm(
        "system",
        "user",
        350,
        client=client,
        provider="xai",
        model="grok-4.7",
    )
    kw = client.chat.completions.kwargs
    assert kw["extra_body"] == {"reasoning_effort": "xhigh"}
    assert kw["max_tokens"] == 8192
    assert kw["timeout"] == 120.0


# ── brain tax friction ──
# Tax/fee friction nudge: the analyst gets a soft advisory line when a SELL


def _state(action="SELL", size=1.0, pnl=10.0):
    return {"signal": {"action": action}, "position": {"size": size, "unrealized_pnl": pnl}}


def test_silent_without_position():
    assert HydraBrain._format_tax_friction(_state(size=0.0, pnl=10.0)) == ""


def test_silent_on_malformed_state():
    assert HydraBrain._format_tax_friction({}) == ""
    assert (
        HydraBrain._format_tax_friction(
            {"signal": {"action": "SELL"}, "position": {"unrealized_pnl": "n/a"}}
        )
        == ""
    )


def test_env_zero_disables(monkeypatch):
    monkeypatch.setenv("HYDRA_TAX_FRICTION_FLOOR_USD", "0")
    assert HydraBrain._format_tax_friction(_state(pnl=10.0)) == ""


def test_env_garbage_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("HYDRA_TAX_FRICTION_FLOOR_USD", "not-a-number")
    out = HydraBrain._format_tax_friction(_state(pnl=10.0))
    assert "TAX/FEE FRICTION" in out


# ── brain tool use ──
# Unit tests for Phase 5: HydraBrain tool-use loop.


# Ensure the env flag isn't leaked in from a shell session
os.environ.pop("HYDRA_BRAIN_TOOLS_ENABLED", None)
os.environ.pop("HYDRA_DEBUG_TOOLS", None)


# ═══════════════════════════════════════════════════════════════
# Fake Anthropic response builders
# ═══════════════════════════════════════════════════════════════


@dataclass
class _FakeUsage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class _FakeTextBlock:
    text: str
    type: str = "text"


@dataclass
class _FakeToolUseBlock:
    id: str
    name: str
    input: Dict[str, Any]
    type: str = "tool_use"


@dataclass
class _FakeResponse:
    content: List[Any] = field(default_factory=list)
    stop_reason: str = "end_turn"
    usage: _FakeUsage = field(default_factory=_FakeUsage)


class _ScriptedMessages:
    """Replaces Anthropic messages API with a deterministic script.

    scripted_responses: consumed in order per create() call. Test authors
    queue [resp1, resp2, ...] and each create() pops from the front.
    last_request captures the kwargs for assertion.
    """

    def __init__(self, scripted_responses: List[_FakeResponse]):
        self._queue = list(scripted_responses)
        self.calls: List[Dict[str, Any]] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._queue:
            raise AssertionError("scripted response queue exhausted")
        return self._queue.pop(0)


class _FakeClient:
    def __init__(self, scripted_responses: List[_FakeResponse]):
        self.messages = _ScriptedMessages(scripted_responses)


# ═══════════════════════════════════════════════════════════════
# Brain builder: strip the real anthropic client
# ═══════════════════════════════════════════════════════════════


def _make_brain_with_fake_client(
    fake_client: _FakeClient,
    dispatcher: Any = None,
    enable: bool = True,
) -> HydraBrain:
    # Construct with a dummy key, then swap the client
    brain = HydraBrain(
        anthropic_key="sk-ant-fake-test",
        tool_dispatcher=dispatcher,
        enable_tool_use=enable,
    )
    brain.primary_client = fake_client
    return brain


# ═══════════════════════════════════════════════════════════════
# Gating
# ═══════════════════════════════════════════════════════════════


class TestGating(unittest.TestCase):
    def test_default_is_disabled(self):
        # No dispatcher + no flag → tool-use off
        brain = HydraBrain(anthropic_key="sk-ant-fake")
        self.assertFalse(brain._tool_use_enabled)

    def test_env_flag_enables(self):
        dispatcher = MagicMock()
        os.environ["HYDRA_BRAIN_TOOLS_ENABLED"] = "1"
        try:
            brain = HydraBrain(
                anthropic_key="sk-ant-fake",
                tool_dispatcher=dispatcher,
            )
            self.assertTrue(brain._tool_use_enabled)
        finally:
            os.environ.pop("HYDRA_BRAIN_TOOLS_ENABLED", None)


# ═══════════════════════════════════════════════════════════════
# Content block normalization
# ═══════════════════════════════════════════════════════════════


class TestContentBlockToDict(unittest.TestCase):
    def test_text_block_object(self):
        b = _FakeTextBlock(text="hello")
        out = HydraBrain._content_block_to_dict(b)
        self.assertEqual(out, {"type": "text", "text": "hello"})

    def test_dict_passthrough(self):
        d = {"type": "text", "text": "hi"}
        self.assertIs(HydraBrain._content_block_to_dict(d), d)

    def test_unknown_type_marker(self):
        out = HydraBrain._content_block_to_dict(MagicMock(type="bogus"))
        self.assertEqual(out["type"], "text")
        self.assertIn("bogus", out["text"])


# ═══════════════════════════════════════════════════════════════
# Tool-use loop semantics
# ═══════════════════════════════════════════════════════════════


class TestToolUseLoop(unittest.TestCase):
    def _fake_response_text(self, text: str, tokens=(10, 5)) -> _FakeResponse:
        return _FakeResponse(
            content=[_FakeTextBlock(text=text)],
            stop_reason="end_turn",
            usage=_FakeUsage(tokens[0], tokens[1]),
        )

    def _fake_response_tool_use(
        self, tool_id: str, tool_name: str, tool_input: Dict, tokens=(8, 4)
    ) -> _FakeResponse:
        return _FakeResponse(
            content=[_FakeToolUseBlock(id=tool_id, name=tool_name, input=tool_input)],
            stop_reason="tool_use",
            usage=_FakeUsage(tokens[0], tokens[1]),
        )

    def test_iteration_cap_bounds_runaway(self):
        # LLM keeps calling tools forever — loop must bail at the cap
        forever_tool_calls = [
            self._fake_response_tool_use(f"tu{i}", "list_presets", {}, tokens=(5, 2))
            for i in range(10)
        ]
        fake = _FakeClient(forever_tool_calls)
        dispatcher = MagicMock()
        dispatcher.execute.return_value = {"success": True, "data": []}
        brain = _make_brain_with_fake_client(fake, dispatcher=dispatcher)
        brain._tool_iterations_cap = 3

        text, _tin, _tout, calls = brain._call_llm_with_tools(
            "system",
            "user",
            tools=[],
            caller="brain:analyst",
        )
        # Hit the cap → returns empty text; dispatcher invoked exactly cap times
        self.assertEqual(text, "")
        self.assertEqual(calls, 3)

    def test_exception_fallback_empty_text(self):
        # API call raises — loop catches, returns (""\, accumulated tokens so far, 0)
        fake = MagicMock()
        fake.messages.create.side_effect = RuntimeError("api dead")
        dispatcher = MagicMock()
        brain = _make_brain_with_fake_client(fake, dispatcher=dispatcher)

        text, tok_in, tok_out, calls = brain._call_llm_with_tools(
            "system",
            "user",
            tools=[],
            caller="brain:analyst",
        )
        self.assertEqual(text, "")
        self.assertEqual(calls, 0)

    def test_non_anthropic_returns_empty_defensively(self):
        # If someone calls _call_llm_with_tools on a non-anthropic brain,
        # it should bail gracefully, not crash.
        dispatcher = MagicMock()
        if not hydra_brain.HAS_OPENAI:
            self.skipTest("openai SDK not installed")
        brain = HydraBrain(xai_key="xai-fake", tool_dispatcher=dispatcher, enable_tool_use=True)
        text, tok_in, tok_out, calls = brain._call_llm_with_tools(
            "system",
            "user",
            tools=[],
            caller="brain:analyst",
        )
        self.assertEqual(text, "")
        self.assertEqual(tok_in, 0)
        self.assertEqual(tok_out, 0)

    def test_token_accumulation_across_iterations(self):
        fake = _FakeClient(
            [
                self._fake_response_tool_use("tu1", "list_presets", {}, tokens=(10, 3)),
                self._fake_response_tool_use("tu2", "list_presets", {}, tokens=(11, 4)),
                self._fake_response_text('{"thesis": "done"}', tokens=(12, 5)),
            ]
        )
        dispatcher = MagicMock()
        dispatcher.execute.return_value = {"success": True, "data": []}
        brain = _make_brain_with_fake_client(fake, dispatcher=dispatcher)
        _text, tok_in, tok_out, calls = brain._call_llm_with_tools(
            "system",
            "user",
            tools=[],
            caller="brain:analyst",
        )
        self.assertEqual(tok_in, 10 + 11 + 12)
        self.assertEqual(tok_out, 3 + 4 + 5)
        self.assertEqual(calls, 2)

    def test_missing_dispatcher_returns_error_tool_result(self):
        # If somehow we enter the loop without a dispatcher, we still must
        # produce valid tool_result blocks (with is_error=True) — crashing
        # here would corrupt deliberate()'s token accounting.
        fake = _FakeClient(
            [
                self._fake_response_tool_use("tu1", "list_presets", {}),
                self._fake_response_text('{"thesis": "no tool"}'),
            ]
        )
        brain = _make_brain_with_fake_client(fake, dispatcher=None, enable=False)
        # Bypass the gating to exercise the defensive path
        brain._tool_dispatcher = None
        brain._tool_use_enabled = True  # force the path
        brain.primary_provider = "anthropic"
        text, _tin, _tout, calls = brain._call_llm_with_tools(
            "system",
            "user",
            tools=[],
            caller="brain:analyst",
        )
        self.assertEqual(text, '{"thesis": "no tool"}')
        self.assertEqual(calls, 0)  # nothing dispatched


# ═══════════════════════════════════════════════════════════════
# Analyst / risk branching
# ═══════════════════════════════════════════════════════════════


class TestAnalystRiskBranching(unittest.TestCase):
    def test_analyst_takes_tool_path_when_enabled(self):
        fake = _FakeClient(
            [
                _FakeResponse(
                    content=[
                        _FakeTextBlock(
                            text='{"thesis": "t", "signal_agreement": true, '
                            '"suggested_action": "BUY", "conviction": 0.7}'
                        )
                    ],
                    stop_reason="end_turn",
                    usage=_FakeUsage(20, 15),
                ),
            ]
        )
        dispatcher = MagicMock()
        brain = _make_brain_with_fake_client(fake, dispatcher=dispatcher)
        self.assertTrue(brain._tool_use_enabled)
        state = {
            "pair": "SOL/USDC",
            "price": 100.0,
            "signal": {"action": "BUY", "confidence": 0.8, "reason": "test"},
            "regime": "TREND_UP",
            "strategy": "MOMENTUM",
            "indicators": {},
            "portfolio": {"equity": 100, "balance": 100, "pnl_pct": 0.0, "max_drawdown_pct": 0.0},
            "performance": {
                "total_trades": 0,
                "win_count": 0,
                "loss_count": 0,
                "fee_paid": 0.0,
                "realized_pnl": 0.0,
            },
            "position": {"size": 0, "avg_entry": 0, "unrealized_pnl": 0},
            "portfolio_overview": {},
        }
        parsed, _tin, _tout = brain._run_quant(state)
        self.assertIsNotNone(parsed)
        self.assertIn("thesis", parsed)


# ═══════════════════════════════════════════════════════════════
# Risk Manager size_multiplier clamp
# ═══════════════════════════════════════════════════════════════


class TestRiskManagerSizeMultiplierClamp(unittest.TestCase):
    """A model hallucination can emit size_multiplier outside [0.0, 1.5]
    or as a non-numeric. Downstream Kelly sizing multiplies balance by this
    directly, so the clamp in _run_risk_manager is load-bearing."""

    def _state(self):
        return {
            "asset": "SOL/USDC",
            "signal": {"action": "BUY", "confidence": 0.72, "reason": "test"},
            "regime": "TREND_UP",
            "strategy": "MOMENTUM",
            "indicators": {},
            "portfolio": {"equity": 100, "balance": 100, "pnl_pct": 0.0, "max_drawdown_pct": 0.0},
            "performance": {
                "total_trades": 0,
                "win_count": 0,
                "loss_count": 0,
                "fee_paid": 0.0,
                "realized_pnl": 0.0,
            },
            "position": {"size": 0, "avg_entry": 0, "unrealized_pnl": 0},
            "portfolio_overview": {},
        }

    def _brain_returning(self, raw_value) -> HydraBrain:
        """Make a brain whose Risk Manager returns the given size_multiplier."""
        # Build a full, otherwise-valid risk response so _parse_json succeeds.
        payload = {
            "decision": "CONFIRM",
            "final_action": "BUY",
            "size_multiplier": raw_value,
            "reasoning": "test",
            "risk_flags": [],
            "portfolio_health": "HEALTHY",
        }
        fake = _FakeClient(
            [
                _FakeResponse(
                    content=[_FakeTextBlock(text=json.dumps(payload))],
                    stop_reason="end_turn",
                    usage=_FakeUsage(10, 5),
                )
            ]
        )
        # Tool-use disabled so _run_risk_manager takes the legacy _call_llm path
        return _make_brain_with_fake_client(fake, enable=False)

    def test_non_numeric_defaults_to_one(self):
        brain = self._brain_returning("abc")
        parsed, _tin, _tout = brain._run_risk_manager(self._state(), {"thesis": "t"})
        self.assertEqual(parsed["size_multiplier"], 1.0)


# ── llm verdict merge ──
# One rule for applying the LLM's verdict, on fresh and cached ticks.


PAIR = "BTC/USD"
FRESH_QI = {
    "funding_bps_8h": 5.0,
    "oi_price_regime": "neutral",
    "cvd_divergence_sigma": 0.1,
    "basis_apr_pct": 5.0,
    "oi_delta_1h_pct": 0.0,
    "staleness_s": 10.0,
}


def test_merge_rule_table():
    assert merge_llm_verdict("SELL", "BUY") == "HOLD"  # no unsignalled entry
    assert merge_llm_verdict("BUY", "HOLD") == "HOLD"  # veto
    assert merge_llm_verdict("SELL", "HOLD") == "HOLD"  # veto an exit
    assert merge_llm_verdict("BUY", "SELL") == "SELL"  # entry -> exit
    assert merge_llm_verdict("BUY", "BUY") == "BUY"
    assert merge_llm_verdict("HOLD", "BUY") == "HOLD"  # never from HOLD
    assert merge_llm_verdict("BUY", "maybe") == "BUY"  # unparseable: no change
    assert merge_llm_verdict("BUY", None) == "BUY"


def _decision(action, final, size=1.0, summary="llm"):
    return BrainDecision(
        action=action,
        final_signal=final,
        confidence_adj=0.5,
        size_multiplier=size,
        analyst_reasoning="",
        risk_reasoning="",
        combined_summary=summary,
        fallback=False,
    )


def _agent_llm_verdict_merge(decision, calls=None):
    agent = HydraAgent.__new__(HydraAgent)
    agent.engines = {PAIR: HydraEngine(initial_balance=1000, asset=PAIR)}

    class _Brain:
        api_available = True

        def deliberate(self, state):
            if calls is not None:
                calls.append(state["signal"]["action"])
            return decision

    agent.brain = _Brain()
    agent._last_ai_decision = {}
    agent._last_brain_candle_ts = {}
    agent._current_portfolio_summary = {}
    agent._portfolio_guidance = None
    agent.ticker_stream = type("T", (), {"latest_ticker": lambda self, pair: {}})()
    agent._build_quant_indicators = lambda pair, state: None
    agent._build_triangle_context = lambda *a, **k: {}
    return agent


def _state_llm_verdict_merge(action, reason="engine", size=0.5, avg=100.0, price=100.0, ts=1000.0):
    return {
        "signal": {"action": action, "confidence": 0.8, "reason": reason},
        "price": price,
        "position": {"size": size, "avg_entry": avg},
        "quant_indicators": dict(FRESH_QI),
        "candles": [{"t": ts}],
    }


def test_override_cannot_flip_a_sell_into_a_buy(monkeypatch):
    monkeypatch.delenv("HYDRA_QUANT_INDICATORS_DISABLED", raising=False)
    agent = _agent_llm_verdict_merge(_decision("OVERRIDE", "BUY"))
    state = _state_llm_verdict_merge("SELL")
    agent._apply_brain(PAIR, state, {})
    assert state["signal"]["action"] == "HOLD"


def test_confirm_with_hold_verdict_vetoes_the_fresh_buy(monkeypatch):
    monkeypatch.delenv("HYDRA_QUANT_INDICATORS_DISABLED", raising=False)
    agent = _agent_llm_verdict_merge(_decision("CONFIRM", "HOLD"))
    state = _state_llm_verdict_merge("BUY", size=0.0, avg=0.0)
    agent._apply_brain(PAIR, state, {})
    assert state["signal"]["action"] == "HOLD"


def test_cache_is_keyed_by_engine_action(monkeypatch):
    monkeypatch.delenv("HYDRA_QUANT_INDICATORS_DISABLED", raising=False)
    calls = []
    agent = _agent_llm_verdict_merge(_decision("CONFIRM", "SELL"), calls)
    agent._apply_brain(PAIR, _state_llm_verdict_merge("SELL", ts=5000.0), {})
    assert calls == ["SELL"]
    buy = _state_llm_verdict_merge("BUY", size=0.5, ts=5000.0)
    agent._apply_brain(PAIR, buy, {})
    assert calls == ["SELL", "BUY"]  # deliberated, not replayed


def test_same_question_on_the_same_candle_replays(monkeypatch):
    monkeypatch.delenv("HYDRA_QUANT_INDICATORS_DISABLED", raising=False)
    calls = []
    agent = _agent_llm_verdict_merge(_decision("OVERRIDE", "HOLD"), calls)
    first = _state_llm_verdict_merge("BUY", size=0.0, avg=0.0, ts=7000.0)
    agent._apply_brain(PAIR, first, {})
    second = _state_llm_verdict_merge("BUY", size=0.0, avg=0.0, ts=7000.0)
    agent._apply_brain(PAIR, second, {})
    assert calls == ["BUY"]
    assert second["signal"]["action"] == "HOLD"


def test_kill_switch_keeps_the_cached_llm_veto(monkeypatch):
    monkeypatch.setenv("HYDRA_QUANT_INDICATORS_DISABLED", "1")
    agent = _agent_llm_verdict_merge(_decision("OVERRIDE", "HOLD"))
    agent._apply_brain(PAIR, _state_llm_verdict_merge("BUY", size=0.0, avg=0.0, ts=9000.0), {})
    again = _state_llm_verdict_merge("BUY", size=0.0, avg=0.0, ts=9000.0)
    agent._apply_brain(PAIR, again, {})
    assert again["signal"]["action"] == "HOLD"


def test_zero_sized_profitable_exit_is_rescued_by_qfe(monkeypatch):
    monkeypatch.delenv("HYDRA_QUANT_INDICATORS_DISABLED", raising=False)
    agent = _agent_llm_verdict_merge(_decision("CONFIRM", "SELL", size=0.0))
    state = _state_llm_verdict_merge("SELL", size=1.0, avg=100.0, price=103.0)  # +3% in profit
    agent._apply_brain(PAIR, state, {})
    assert state["signal"]["action"] == "SELL"
    assert state["signal"]["reason"].startswith("[QFE PROFIT EXIT]")
    assert state["ai_decision"]["size_multiplier"] == 1.0


def test_zero_sized_losing_exit_is_an_explicit_hold(monkeypatch):
    monkeypatch.delenv("HYDRA_QUANT_INDICATORS_DISABLED", raising=False)
    agent = _agent_llm_verdict_merge(_decision("CONFIRM", "SELL", size=0.0))
    state = _state_llm_verdict_merge("SELL", size=1.0, avg=100.0, price=97.0)
    agent._apply_brain(PAIR, state, {})
    assert state["signal"]["action"] == "HOLD"
    assert "exit sized 0" in state["signal"]["reason"]


def test_adjust_keeps_the_engine_reason_for_the_rail(monkeypatch):
    monkeypatch.delenv("HYDRA_QUANT_INDICATORS_DISABLED", raising=False)
    agent = _agent_llm_verdict_merge(_decision("ADJUST", "SELL", size=0.6))
    reason = "Momentum fading: RSI 88.0 > 85 extreme overbought"
    state = _state_llm_verdict_merge("SELL", reason=reason, size=1.0)
    agent._apply_brain(PAIR, state, {})
    assert state["signal"]["action"] == "SELL"
    assert "extreme overbought" in state["signal"]["reason"]


def test_sell_with_no_inventory_skips_the_llm(monkeypatch):
    monkeypatch.delenv("HYDRA_QUANT_INDICATORS_DISABLED", raising=False)
    calls = []
    agent = _agent_llm_verdict_merge(_decision("OVERRIDE", "BUY"), calls)
    state = _state_llm_verdict_merge("SELL", size=0.0, avg=0.0)
    agent._apply_brain(PAIR, state, {})
    assert calls == []
    assert state["signal"]["action"] == "SELL"  # inert: engine cannot sell nothing


def test_coordinator_does_not_relabel_a_protected_flatten():
    states = {
        "SOL/USD": {
            "signal": {
                "action": "SELL",
                "confidence": 0.7,
                "reason": "HOLD_THROUGH:force_flatten|Defensive",
            }
        },
        "BTC/USD": {"signal": {"action": "BUY", "confidence": 0.7, "reason": "entry"}},
    }
    overrides = {
        "SOL/USD": {
            "action": "ADJUST",
            "signal": "BUY",
            "confidence_adj": 0.8,
            "reason": "Cross-pair: BTC recovering",
        },
        "BTC/USD": {
            "action": "ADJUST",
            "signal": "BUY",
            "confidence_adj": 0.9,
            "reason": "Cross-pair: confluence",
            "swap": None,
        },
    }
    swaps = HydraAgent._apply_cross_pair_overrides(states, overrides)
    assert states["SOL/USD"]["signal"]["reason"].startswith("HOLD_THROUGH:force_flatten")
    assert states["SOL/USD"]["signal"]["action"] == "SELL"
    assert states["BTC/USD"]["signal"]["reason"].startswith("[CROSS-PAIR]")
    assert swaps == []


def test_format_includes_heartbeat_ok_and_no_force_language():
    state = {
        "quant_indicators": {
            "funding_bps_8h": 1.0,
            "oi_delta_1h_pct": 0.1,
            "oi_price_regime": "neutral",
            "basis_apr_pct": 5.0,
            "cvd_divergence_sigma": 0.0,
            "staleness_s": 1.0,
            "heartbeat": {
                "status": "ok",
                "p_up": 0.72,
                "L": 0.9,
                "candle_progress": 0.4,
            },
        }
    }
    block = HydraBrain._format_quant_indicators(state)
    assert "heartbeat: status=ok p_up=0.72" in block
    assert "ADVISORY only" in block
    assert "NEVER set force_hold" in block
    assert "NEVER authorize or block live orders" in block


def test_silent_at_or_above_floor():
    assert HydraBrain._format_tax_friction(_state(pnl=TAX_FRICTION_FLOOR_USD)) == ""
    assert HydraBrain._format_tax_friction(_state(pnl=120.0)) == ""
