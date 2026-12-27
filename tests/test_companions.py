"""Companions."""

from __future__ import annotations

import json
import pathlib
import shutil
import tempfile
import time

import pytest

import hydra_companions.companion as comp_mod
import hydra_companions.config as cfg
from hydra_companions import tools_readonly, tools_readonly as t
from hydra_companions.companion import Companion, _build_mode_scrub_patterns, _scrub_mode_labels
from hydra_companions.compiler import load_all_souls, load_soul
from hydra_companions.coordinator import CompanionCoordinator
from hydra_companions.executor import LadderProposal, LadderRung, new_ladder_id
from hydra_companions.intent_classifier import IntentClassifier
from hydra_companions.ladder_watcher import LadderWatcher
from hydra_companions.memory import MEMORY_BUDGET_BYTES, DistilledMemory
from hydra_companions.nudge_scheduler import NudgeScheduler
from hydra_companions.providers import ProviderClient, ProviderResponse
from hydra_companions.router import Router
from hydra_engine import Candle

# ── companion classifier ──
# Intent classifier tests — heuristic rules.


ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_empty_default():
    c = IntentClassifier()
    r = c.classify("")
    assert r.intent == "small_talk"
    assert r.method == "default"


# ── companion clear transcript ──
# Transcript clear tests — /clear slash command.


class FakeBC:
    latest_state = {}
    msgs = []

    def broadcast_message(self, t, p):
        self.msgs.append((t, p))


class FakeAgent:
    broadcaster = FakeBC()


class StubProvider:
    def call(self, **kw):
        return ProviderResponse(
            text="ok", tokens_in=1, tokens_out=1, cost_usd=0, model_id="fake", provider="fake"
        )


def _fresh_comp(tmp_dir, sid="apex"):
    cfg.TRANSCRIPTS_DIR = tmp_dir
    # companion.py captured the original TRANSCRIPTS_DIR at import time
    import hydra_companions.companion as comp_mod

    comp_mod.TRANSCRIPTS_DIR = tmp_dir
    souls = load_all_souls()
    return Companion(
        soul=souls[sid],
        agent=FakeAgent(),
        router=Router(),
        classifier=IntentClassifier(),
        provider=StubProvider(),
        user_id="test",
    )


def test_clear_transcript_empties_memory_and_file():
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        comp = _fresh_comp(tmp)
        comp.respond("hi")
        comp.respond("again")
        # transcript has user+assistant per turn -> 4 entries
        assert len(comp.transcript) == 4
        removed = comp.clear_transcript()
        assert removed == 4
        assert comp.transcript == []
        assert not (tmp / "test_apex.jsonl").exists()


def test_coordinator_clear_one():
    # integration-light: the coordinator's handler dispatches to the
    # right companion and returns removed count
    import hydra_companions.companion as comp_mod
    from hydra_companions.coordinator import CompanionCoordinator

    with tempfile.TemporaryDirectory() as td:
        cfg.TRANSCRIPTS_DIR = pathlib.Path(td)
        comp_mod.TRANSCRIPTS_DIR = pathlib.Path(td)

        class Agent:
            class BC:
                latest_state = {}

                def broadcast_message(self, *a, **kw):
                    pass

            broadcaster = BC()

        coord = CompanionCoordinator(Agent())
        coord.get("apex").provider = StubProvider()
        coord.get("apex").respond("seeded")
        r = coord.handle_clear_transcript({"companion_id": "apex"})
        assert r["success"]
        assert r["removed"] >= 1
        assert coord.get("apex").transcript == []


def test_coordinator_clear_all():
    import hydra_companions.companion as comp_mod
    from hydra_companions.coordinator import CompanionCoordinator

    with tempfile.TemporaryDirectory() as td:
        cfg.TRANSCRIPTS_DIR = pathlib.Path(td)
        comp_mod.TRANSCRIPTS_DIR = pathlib.Path(td)

        class Agent:
            class BC:
                latest_state = {}

                def broadcast_message(self, *a, **kw):
                    pass

            broadcaster = BC()

        coord = CompanionCoordinator(Agent())
        stub = StubProvider()
        for sid in ("athena", "apex", "broski"):
            coord.get(sid).provider = stub
            coord.get(sid).respond(f"seed {sid}")
        r = coord.handle_clear_transcript({"scope": "all"})
        assert r["success"]
        assert r["scope"] == "all"
        for sid in ("athena", "apex", "broski"):
            assert coord.get(sid).transcript == []


# ── companion compiler ──
# Compiler tests — soul JSON -> system prompt.


# ───────────────────────────────────────────────────────────────
# v1.1 CBP-hybrid section tests
# ───────────────────────────────────────────────────────────────


def test_v11_tool_access_allowlist_populated_all_souls():
    souls = load_all_souls()
    expected_new = {"get_order_journal", "get_chart_snapshot", "get_chart_summary"}
    for cid, compiled in souls.items():
        assert len(compiled.tool_access) >= 9, (
            f"{cid}: tool_access too small ({len(compiled.tool_access)})"
        )
        assert expected_new.issubset(compiled.tool_access), (
            f"{cid}: missing v1.1 tools {expected_new - compiled.tool_access}"
        )


def test_v11_athena_broski_hybrid_content_present():
    """Athena + Broski have re-shaped (not newly curated) hybrid content;
    verify representative elements render."""
    souls = load_all_souls()
    assert "Benjamin Graham" in souls["athena"].system_prompt
    assert "Jacob" in souls["athena"].system_prompt or "nephew" in souls["athena"].system_prompt
    assert "walk-before-revise" in souls["athena"].system_prompt

    assert "2017" in souls["broski"].system_prompt
    assert "vibe-check-before-size-up" in souls["broski"].system_prompt


def test_v11_condition_rendering_handles_always_and_leaves():
    from hydra_companions.compiler import _render_condition_plain

    assert _render_condition_plain("always") == "always"
    assert _render_condition_plain(None) == "always"
    leaf = {"field": "engine:regime.val", "op": "eq", "value": "RANGING"}
    out = _render_condition_plain(leaf)
    assert "engine:regime.val" in out
    assert "==" in out
    assert "RANGING" in out
    all_cond = {"all": [leaf, {"field": "x", "op": "gt", "value": 5}]}
    out = _render_condition_plain(all_cond)
    assert "AND" in out
    any_cond = {"any": [leaf, {"field": "x", "op": "gt", "value": 5}]}
    assert "OR" in _render_condition_plain(any_cond)
    not_cond = {"not": leaf}
    assert _render_condition_plain(not_cond).startswith("NOT")


# ── companion compiler errors ──
# Error-path tests for hydra_companions.compiler.


def _seed_good_souls(dst: pathlib.Path) -> None:
    src = ROOT / "hydra_companions" / "souls"
    for f in src.glob("*.soul.json"):
        shutil.copy(f, dst / f.name)


def test_load_all_souls_skips_missing_required_keys():
    """Soul missing required fields raises in compile_soul → caught + skipped."""
    with tempfile.TemporaryDirectory() as td:
        tdp = pathlib.Path(td)
        _seed_good_souls(tdp)
        (tdp / "incomplete.soul.json").write_text(
            json.dumps({"id": "incomplete"}), encoding="utf-8"
        )
        souls = load_all_souls(tdp)
        assert "incomplete" not in souls
        assert set(souls.keys()) == {"apex", "athena", "broski"}


def test_load_soul_raises_runtimeerror_on_missing_file():
    """Single-soul loader raises typed RuntimeError, not raw OSError."""
    with tempfile.TemporaryDirectory() as td:
        with pytest.raises(RuntimeError, match=r"load_soul.*failed to read"):
            load_soul("nonexistent", pathlib.Path(td))


def test_load_soul_accepts_str_path():
    with tempfile.TemporaryDirectory() as td:
        tdp = pathlib.Path(td)
        _seed_good_souls(tdp)
        soul = load_soul("apex", td)  # str, not Path
        assert soul.id == "apex"


# ── companion ladder watcher ──
# LadderWatcher tests — Phase 4.


class StubBroadcaster:
    def __init__(self, state):
        self.latest_state = state
        self.msgs = []

    def broadcast_message(self, t, p):
        self.msgs.append((t, p))


class StubCLI:
    """Mirrors the real KrakenCLI.cancel_order signature (positional *txids
    only) so the kwargs-call regression fixed in v2.26.2 fails here the way
    it did in production."""

    def __init__(self, *, fail=False):
        self.fail = fail
        self.cancels = []

    def cancel_order(self, *txids):
        self.cancels.append(txids)
        if self.fail:
            return {"error": "EOrder:Unknown order"}
        return {"count": len(txids)}


class StubAgent:
    def __init__(self, bc, cli=None):
        self.broadcaster = bc
        self.kraken_cli = cli if cli is not None else StubCLI()


def _ladder(side="buy"):
    return LadderProposal(
        proposal_id=new_ladder_id(),
        companion_id="broski",
        user_id="local",
        pair="SOL/USDC",
        side=side,
        total_size=0.2,
        rungs=(LadderRung(0.5, 141.0), LadderRung(0.5, 140.0)),
        stop_loss=138.0,
        invalidation_price=138.5,
        rationale="",
    )


def _placed_rungs():
    return [
        {
            "idx": 0,
            "userref": 111,
            "size": 0.1,
            "limit_price": 141.0,
            "status": "placed",
            "txid": "TX-1",
        },
        {
            "idx": 1,
            "userref": 222,
            "size": 0.1,
            "limit_price": 140.0,
            "status": "placed",
            "txid": "TX-2",
        },
    ]


def test_no_invalidation_when_price_above():
    bc = StubBroadcaster({"pairs": {"SOL/USDC": {"price": 140.0}}})  # still above inv=138.5
    w = LadderWatcher(agent=StubAgent(bc), broadcaster=bc)
    w.register(_ladder(), _placed_rungs(), autostart=False)
    w._tick()
    assert not any(t == "companion.ladder.invalidation_triggered" for t, _ in bc.msgs)


def test_does_not_fire_twice():
    bc = StubBroadcaster({"pairs": {"SOL/USDC": {"price": 137.0}}})
    w = LadderWatcher(agent=StubAgent(bc), broadcaster=bc)
    w.register(_ladder(), _placed_rungs(), autostart=False)
    w._tick()
    w._tick()
    count = sum(1 for t, _ in bc.msgs if t == "companion.ladder.invalidation_triggered")
    assert count == 1


def test_mark_fill_excludes_from_cancel():
    bc = StubBroadcaster({"pairs": {"SOL/USDC": {"price": 137.0}}})
    w = LadderWatcher(agent=StubAgent(bc), broadcaster=bc)
    lad = _ladder()
    w.register(lad, _placed_rungs(), autostart=False)
    w.mark_fill(lad.proposal_id, 0)  # first rung was filled
    w._tick()
    msgs = [p for t, p in bc.msgs if t == "companion.ladder.invalidation_triggered"]
    assert msgs
    # only userref for unfilled rung (222) is listed
    assert 222 in msgs[0]["cancelled_userrefs"]
    assert 111 not in msgs[0]["cancelled_userrefs"]


def test_invalidation_reports_only_acknowledged_cancels():
    """If the exchange rejects the cancel, the userref must NOT be reported
    as cancelled — the pre-fix code claimed success unconditionally."""
    cli = StubCLI(fail=True)
    bc = StubBroadcaster({"pairs": {"SOL/USDC": {"price": 137.0}}})
    w = LadderWatcher(agent=StubAgent(bc, cli=cli), broadcaster=bc)
    w.register(_ladder(), _placed_rungs(), autostart=False)
    w._tick()
    assert len(cli.cancels) == 2  # both attempted
    msgs = [p for t, p in bc.msgs if t == "companion.ladder.invalidation_triggered"]
    assert msgs[0]["cancelled_userrefs"] == []


def test_deregister_removes_ladder():
    bc = StubBroadcaster({"pairs": {"SOL/USDC": {"price": 140.0}}})
    w = LadderWatcher(agent=StubAgent(bc), broadcaster=bc)
    lad = _ladder()
    w.register(lad, _placed_rungs(), autostart=False)
    w.deregister(lad.proposal_id)
    assert w.active_count() == 0


# ── companion memory ──
# Distilled memory tests — Phase 5.


def _fresh(tmp: pathlib.Path):
    return DistilledMemory(user_id="test", companion_id="apex", root=tmp)


def test_dedupe_same_fact_refreshes_ts():
    with tempfile.TemporaryDirectory() as td:
        m = _fresh(pathlib.Path(td))
        m.remember("goals", "x")
        first_ts = m.recall("goals")[0].ts
        m.remember("goals", "x")
        second_ts = m.recall("goals")[0].ts
        assert second_ts >= first_ts
        assert len(m.recall("goals")) == 1


def test_forget_topic():
    with tempfile.TemporaryDirectory() as td:
        m = _fresh(pathlib.Path(td))
        m.remember("goals", "x")
        m.remember("risk_tolerance", "y")
        removed = m.forget("goals")
        assert removed == 1
        assert not m.recall("goals")
        assert m.recall("risk_tolerance")


def test_forget_all():
    with tempfile.TemporaryDirectory() as td:
        m = _fresh(pathlib.Path(td))
        m.remember("goals", "x")
        m.remember("risk_tolerance", "y")
        assert m.forget(None) == 2
        assert not m.recall()


def test_persistence_round_trip():
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        m1 = _fresh(root)
        m1.remember("goals", "saving for college")
        # Reload
        m2 = _fresh(root)
        assert any(e.fact == "saving for college" for e in m2.recall("goals"))


def test_budget_survives_reload():
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        m1 = _fresh(root)
        for i in range(200):
            m1.remember("notes", f"fact number {i} " + "x" * 80)
        m2 = _fresh(root)  # persisted JSONL must already be within budget
        assert len(m2._render().encode("utf-8")) <= MEMORY_BUDGET_BYTES


def test_oversized_fact_capped():
    with tempfile.TemporaryDirectory() as td:
        m = _fresh(pathlib.Path(td))
        m.remember("dump", "y" * 10_000)
        entries = m.recall("dump")
        assert len(entries) == 1
        assert len(entries[0].fact.encode("utf-8")) <= MEMORY_BUDGET_BYTES
        assert entries[0].fact.endswith("...[trunc]")


def test_compose_block_groups_by_topic():
    with tempfile.TemporaryDirectory() as td:
        m = _fresh(pathlib.Path(td))
        m.remember("goals", "A")
        m.remember("goals", "B")
        m.remember("risk_tolerance", "C")
        block = m.compose_block()
        assert "**goals**" in block
        assert "**risk_tolerance**" in block
        assert "A" in block and "B" in block and "C" in block


# ── companion mode scrub ──
# Mode-label scrub tests.


def _scrub(text: str, modes: tuple[str, ...]) -> str:
    return _scrub_mode_labels(text, _build_mode_scrub_patterns(modes))


# ─── bracket / paren tags ─────────────────────────────────────────────


# ─── line-leading labels ──────────────────────────────────────────────


# ─── inline meta phrases ──────────────────────────────────────────────


# ─── natural-English survival (no false positives) ────────────────────


def test_no_modes_returns_unchanged():
    text = "[mentor] something"
    out = _scrub(text, ())
    assert out == text


# ─── multi-soul coverage ──────────────────────────────────────────────


# ─── combined / adversarial ───────────────────────────────────────────


# ─── layer-1 (prompt) safeguard still present ─────────────────────────

# ── companion nudges ──
# Nudge scheduler tests — Phase 6.


def test_nudges_are_opt_in(monkeypatch):
    """Nudges fire on 1h regime flips (no measured edge) and cost an LLM
    call each, so they stay off unless HYDRA_COMPANION_NUDGES=1."""
    from hydra_companions.config import nudges_enabled

    monkeypatch.delenv("HYDRA_COMPANION_DISABLED", raising=False)
    monkeypatch.delenv("HYDRA_COMPANION_NUDGES", raising=False)
    assert nudges_enabled() is False
    monkeypatch.setenv("HYDRA_COMPANION_NUDGES", "0")
    assert nudges_enabled() is False
    monkeypatch.setenv("HYDRA_COMPANION_NUDGES", "1")
    assert nudges_enabled() is True
    monkeypatch.setenv("HYDRA_COMPANION_DISABLED", "1")
    assert nudges_enabled() is False


class StubBroadcaster_nudges:
    def __init__(self, state):
        self.latest_state = state
        self.msgs = []

    def broadcast_message(self, t, p):
        self.msgs.append((t, p))


class StubAgent_nudges:
    def __init__(self, bc):
        self.broadcaster = bc


class StubResult:
    def __init__(self):
        self.message = "regime shifted. heads up."
        self.error = None
        self.model_used = "xai:grok"
        self.tokens_in = 10
        self.tokens_out = 20
        self.cost_usd = 0.0001


class StubCompanion:
    def __init__(self):
        class S:
            display_name = "Apex"

        self.soul = S()
        self.respond_calls = 0

    def respond(self, text, prompt_role="user"):
        self.respond_calls += 1
        self.last_prompt_role = prompt_role
        return StubResult()


class StubCoord:
    def __init__(self):
        self._comps = {"apex": StubCompanion()}

    def get(self, cid, uid="local"):
        return self._comps.get(cid)


def _scheduler(state):
    bc = StubBroadcaster_nudges(state)
    agent = StubAgent_nudges(bc)
    coord = StubCoord()
    return NudgeScheduler(coordinator=coord, agent=agent), bc, coord


def test_fires_on_regime_flip():
    sched, bc, coord = _scheduler({"pairs": {"SOL/USDC": {"regime": "TREND_UP"}}})
    # Prime previous regime so next tick sees a flip.
    sched._tick()  # records TREND_UP, no flip
    sched.agent.broadcaster.latest_state = {"pairs": {"SOL/USDC": {"regime": "VOLATILE"}}}
    sched._state.last_user_msg_ts = 0  # silent user
    sched._state.last_nudge_ts = 0  # no prior nudge
    sched._tick()
    types = [t for t, _ in bc.msgs]
    assert "companion.message.complete" in types


def test_suppressed_after_user_activity():
    sched, bc, coord = _scheduler({"pairs": {"SOL/USDC": {"regime": "TREND_UP"}}})
    sched._tick()  # TREND_UP baseline
    sched.record_user_activity()
    sched.agent.broadcaster.latest_state = {"pairs": {"SOL/USDC": {"regime": "VOLATILE"}}}
    sched._tick()
    # Should NOT fire because user was just active
    assert not bc.msgs


def test_rate_limit_respected():
    sched, bc, coord = _scheduler({"pairs": {"SOL/USDC": {"regime": "TREND_UP"}}})
    sched._tick()  # TREND_UP baseline
    sched._state.last_nudge_ts = time.time()  # just nudged
    sched.agent.broadcaster.latest_state = {"pairs": {"SOL/USDC": {"regime": "VOLATILE"}}}
    sched._tick()
    assert not bc.msgs


def test_mute_silences():
    sched, bc, coord = _scheduler({"pairs": {"SOL/USDC": {"regime": "TREND_UP"}}})
    sched._tick()  # baseline
    sched.mute(3600)
    sched.agent.broadcaster.latest_state = {"pairs": {"SOL/USDC": {"regime": "VOLATILE"}}}
    sched._state.last_user_msg_ts = 0
    sched._state.last_nudge_ts = 0
    sched._tick()
    assert not bc.msgs


# ── companion providers ──
# Provider shim: Anthropic 1.x no longer accepts temperature=.


class _Block:
    type = "text"
    text = "ok"


class _Usage:
    input_tokens = 3
    output_tokens = 5


class _Message:
    content = [_Block()]
    usage = _Usage()
    stop_reason = "end_turn"


class _Messages:
    def __init__(self):
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return _Message()


class _SDK:
    def __init__(self):
        self.messages = _Messages()
        self.timeout_s = None

    def with_options(self, timeout):
        self.timeout_s = timeout
        return self


def test_anthropic_uses_effort_without_temperature_or_extra_body():
    client = ProviderClient()
    sdk = _SDK()
    client._anthropic = sdk
    resp = client._call_anthropic(
        "claude-opus-5-5",
        "system",
        [{"role": "user", "content": "hi"}],
        64,
        0.2,
    )
    assert resp.text == "ok"
    assert resp.provider == "anthropic"
    assert resp.tokens_in == 3
    assert resp.tokens_out == 5
    assert sdk.timeout_s == 110.0
    kwargs = sdk.messages.kwargs
    assert "temperature" not in kwargs
    assert "extra_body" not in kwargs
    assert kwargs["output_config"] == {"effort": "max"}
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["max_tokens"] == 8192


class _Choice:
    class message:
        content = "xai-ok"

    finish_reason = "stop"


class _XAIResponse:
    choices = [_Choice()]
    usage = type("U", (), {"prompt_tokens": 1, "completion_tokens": 2})()


class _XAICompletions:
    def __init__(self):
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return _XAIResponse()


class _XAIChat:
    def __init__(self):
        self.completions = _XAICompletions()


class _XAI:
    def __init__(self):
        self.chat = _XAIChat()

    def with_options(self, timeout):
        self.timeout_s = timeout
        return self


def test_xai_still_passes_temperature_as_a_keyword():
    client = ProviderClient()
    sdk = _XAI()
    client._xai = sdk
    resp = client._call_xai(
        "grok-4.3",
        "system",
        [{"role": "user", "content": "hi"}],
        32,
        0.4,
    )
    assert resp.text == "xai-ok"
    assert resp.provider == "xai"
    assert sdk.chat.completions.kwargs["temperature"] == 0.4
    assert "extra_body" not in sdk.chat.completions.kwargs
    assert sdk.chat.completions.kwargs["max_tokens"] == 32


def test_grok_4_7_asks_for_xhigh_and_keeps_temperature():
    client = ProviderClient()
    sdk = _XAI()
    client._xai = sdk
    client._call_xai(
        "grok-4.7",
        "system",
        [{"role": "user", "content": "hi"}],
        32,
        0.15,
    )
    kwargs = sdk.chat.completions.kwargs
    assert kwargs["temperature"] == 0.15
    assert kwargs["extra_body"] == {"reasoning_effort": "xhigh"}
    assert kwargs["max_tokens"] == 8192
    assert sdk.timeout_s == 110.0


# ── companion rollover ──
# UTC-midnight rollover tests — daily trades + cost counters both


class _BC:
    latest_state = {}

    def broadcast_message(self, *a, **kw):
        pass


class _Agent:
    broadcaster = _BC()
    engines = {}
    _last_kraken_status = "online"


def test_rollover_clears_daily_trades_and_costs():
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        cfg.TRANSCRIPTS_DIR = tmp
        comp_mod.TRANSCRIPTS_DIR = tmp
        coord = CompanionCoordinator(_Agent())
        # Seed state as if some trades and costs already landed today.
        coord._daily_trades[("local", "apex")] = 3
        coord._daily_costs[("local", "apex")] = 1.25
        coord._alert_fired.add(("local", "apex"))
        # Force a day change.
        coord._day_key = "1999-01-01"
        coord._maybe_rollover()
        assert coord._daily_trades == {}
        assert coord._daily_costs == {}
        assert coord._alert_fired == set()
        # Day key advanced.
        assert coord._day_key != "1999-01-01"


# ── companion router ──
# Router tests — per-intent per-companion model selection.


def test_broski_serious_mode_lowers_temperature():
    r = Router()
    normal = r.pick("broski", "trade_proposal", serious_mode=False)
    serious = r.pick("broski", "trade_proposal", serious_mode=True)
    assert serious.temperature < normal.temperature


def test_fallback_chain_returns_other_provider():
    r = Router()
    primary = r.pick("athena", "teaching_explanation")
    fb = r.fallback(primary)
    assert fb is not None
    assert (fb.provider, fb.model_id) != (primary.provider, primary.model_id)


def test_fallback_cascade_returns_none_when_exhausted():
    r = Router()
    primary = r.pick("athena", "teaching_explanation")
    # Try the whole chain + primary
    tried = [f"{primary.provider}:{primary.model_id}"]
    chain = r._fallbacks.get(f"{primary.provider}:{primary.model_id}", [])
    for candidate in chain:
        tried.append(candidate)
    assert r.fallback(primary, already_tried=tried) is None


def test_daily_budget_nonzero():
    r = Router()
    for cid in ("athena", "apex", "broski"):
        assert r.daily_budget_usd(cid) > 0


# ───────────────────────────────────────────────────────────────
# v1.1 — chart_analysis intent + Apex Grok migration
# ───────────────────────────────────────────────────────────────


# ───────────────────────────────────────────────────────────────
# v2.12.5 — journal-visibility patch (classifier coverage)
# ───────────────────────────────────────────────────────────────

# ── companion tools readonly ──
# Read-only tool tests — contract + graceful degradation.


class FakeBroadcaster:
    def __init__(self, state):
        self.latest_state = state


class FakeAgent_tools_readonly:
    def __init__(self, state):
        self.broadcaster = FakeBroadcaster(state)


SAMPLE = {
    "tick": 42,
    "mode": "conservative",
    "pairs": {
        "SOL/USDC": {
            "price": 142.33,
            "regime": "TREND_UP",
            "strategy": "MOMENTUM",
            "indicators": {"rsi": 58.1, "atr_pct": 2.1},
            "last_signal": {"action": "HOLD", "confidence": 0.41},
            "portfolio": {"position": 0.5, "avg_entry": 140.1, "equity": 102.5},
        },
        "BTC/USDC": {
            "price": 58200,
            "regime": "RANGING",
            "strategy": "GRID",
            "indicators": {"rsi": 48.0, "atr_pct": 1.4},
            "last_signal": {"action": "HOLD", "confidence": 0.2},
            "portfolio": {"position": 0.0, "equity": 100.0},
        },
    },
    "balance_usd": {"total_usd": 202.5},
}


def test_get_live_state_trims_fields():
    agent = FakeAgent_tools_readonly(SAMPLE)
    state = tools_readonly.get_live_state(agent)
    assert state["tick"] == 42
    assert "SOL/USDC" in state["pairs"]
    assert state["pairs"]["SOL/USDC"]["rsi"] == 58.1


def test_get_pair_metrics_unknown_pair():
    agent = FakeAgent_tools_readonly(SAMPLE)
    result = tools_readonly.get_pair_metrics(agent, "DOGE/USDC")
    assert "error" in result
    assert "available" in result


def test_get_positions_only_open():
    agent = FakeAgent_tools_readonly(SAMPLE)
    pos = tools_readonly.get_positions(agent)
    assert "SOL/USDC" in pos["open_positions"]
    assert "BTC/USDC" not in pos["open_positions"]


def test_get_balance():
    agent = FakeAgent_tools_readonly(SAMPLE)
    bal = tools_readonly.get_balance(agent)
    assert bal["balance_usd"]["total_usd"] == 202.5


def test_tool_registry_no_write_tools():
    # Enforce that Phase 1 registry contains ONLY read tools.
    forbidden = ("place_order", "cancel_order", "propose_trade", "propose_ladder")
    for f in forbidden:
        assert f not in tools_readonly.TOOL_REGISTRY
    for name in tools_readonly.TOOL_REGISTRY:
        lower = name.lower()
        assert "place" not in lower
        assert "cancel" not in lower
        assert "propose" not in lower


# ── apex tools ──
# Apex/companion tools — v1.1 additions: journal access, chart tools, allowlist.


# ───── Fakes ─────


class FakeBroadcaster_apex_tools:
    def __init__(self, state: dict):
        self.latest_state = state


class FakeEngine:
    def __init__(self, candles):
        self.candles = list(candles)


class FakeAgent_apex_tools:
    def __init__(self, state: dict, engines: dict):
        self.broadcaster = FakeBroadcaster_apex_tools(state)
        self.engines = engines


def _make_candles(n=60, start=100.0, step=0.5):
    out = []
    price = start
    for i in range(n):
        o = price
        h = price + 1.2
        l = price - 1.1
        c = price + (0.3 if i % 3 else -0.4)
        out.append(
            Candle(
                open=o,
                high=h,
                low=l,
                close=c,
                volume=1000 + i * 10,
                timestamp=1_700_000_000 + i * 900,
            )
        )
        price = c + step * (1 if i % 2 else -1)
    return out


def _sample_state():
    # mirrors broadcast snapshot shape; values are plausible enough for tools
    return {
        "tick": 42,
        "mode": "competition",
        "pairs": {
            "BTC/USDC": {
                "regime": "RANGING",
                "strategy": "MEAN_REVERSION",
                "price": 76600.0,
                "indicators": {
                    "rsi": 25.8,
                    "atr_pct": 0.9,
                    "bb_lower": 76500.0,
                    "bb_middle": 76800.0,
                    "bb_upper": 77100.0,
                },
                "last_signal": {"action": "BUY", "confidence": 0.85, "reason": "mr buy"},
                "portfolio": {
                    "position": 0.001,
                    "avg_entry": 76600.0,
                    "unrealized_pnl_pct": 0.0,
                    "equity": 1000.0,
                },
            },
            "SOL/USDC": {
                "regime": "TREND_UP",
                "strategy": "MOMENTUM",
                "price": 85.0,
                "indicators": {
                    "rsi": 62.0,
                    "atr_pct": 1.4,
                    "bb_lower": 82.0,
                    "bb_middle": 84.0,
                    "bb_upper": 86.0,
                },
                "last_signal": {"action": "HOLD", "confidence": 0.55},
                "portfolio": {"position": 0.0, "equity": 1000.0},
            },
        },
        "balance_usd": {"total_usd": 932.53},
        "order_journal": [
            {
                "placed_at": "2026-04-18T08:23:43.231064+00:00",
                "pair": "BTC/USDC",
                "side": "BUY",
                "intent": {"amount": 0.00098908, "limit_price": 76663.86},
                "lifecycle": {
                    "state": "FILLED",
                    "vol_exec": 0.00098908,
                    "avg_fill_price": 76663.86,
                    "fee_quote": 0.18957,
                },
                "decision": {
                    "strategy": "MEAN_REVERSION",
                    "regime": "RANGING",
                    "confidence": 0.8476,
                    "reason": "mr buy",
                },
            },
            {
                "placed_at": "2026-04-18T08:43:43.330623+00:00",
                "pair": "BTC/USDC",
                "side": "BUY",
                "intent": {"amount": 0.00039521, "limit_price": 76546.05},
                "lifecycle": {
                    "state": "FILLED",
                    "vol_exec": 0.00039521,
                    "avg_fill_price": 76546.05,
                    "fee_quote": 0.07563,
                },
                "decision": {
                    "strategy": "MEAN_REVERSION",
                    "regime": "RANGING",
                    "confidence": 0.8515,
                    "reason": "mr buy",
                },
            },
            {
                "placed_at": "2026-04-18T08:19:06.202146+00:00",
                "pair": "BTC/USDC",
                "side": "BUY",
                "intent": {"amount": 0.00090937, "limit_price": 76775.09},
                "lifecycle": {
                    "state": "CANCELLED_UNFILLED",
                    "vol_exec": 0.0,
                    "avg_fill_price": None,
                    "fee_quote": 0.0,
                    "terminal_reason": "Post only order",
                },
                "decision": {
                    "strategy": "MEAN_REVERSION",
                    "regime": "RANGING",
                    "confidence": 0.8198,
                    "reason": "ai adjust buy",
                },
            },
        ],
    }


def _agent():
    return FakeAgent_apex_tools(
        _sample_state(),
        {
            "BTC/USDC": FakeEngine(_make_candles(80, start=76000.0, step=40.0)),
            "SOL/USDC": FakeEngine(_make_candles(80, start=85.0, step=0.3)),
        },
    )


# ───── Allowlist ─────


# ───── get_order_journal ─────


def test_get_order_journal_filter_by_state():
    a = _agent()
    out = t.get_order_journal(a, pair="BTC/USDC", state="FILLED")
    assert out["count"] == 2
    assert all(r["state"] == "FILLED" for r in out["trades"])


def test_get_order_journal_since_iso_filter():
    a = _agent()
    # All three entries are at 08:19, 08:23, 08:43 on 2026-04-18 — filtering
    # to entries at-or-after 08:30 should yield exactly one (the 08:43 fill).
    out = t.get_order_journal(a, pair="BTC/USDC", since_iso="2026-04-18T08:30:00+00:00")
    assert out["count"] == 1
    assert "08:43" in out["trades"][0]["placed_at"]


# ───── get_chart_snapshot ─────


def test_get_chart_snapshot_unknown_pair_returns_error():
    a = _agent()
    out = t.get_chart_snapshot(a, "DOGE/USDC")
    assert "error" in out
    assert "BTC/USDC" in out["available"]


# ───── get_chart_summary ─────


def test_get_chart_summary_clamps_lookback():
    a = _agent()
    out = t.get_chart_summary(a, "BTC/USDC", lookback_n=10_000)
    # Capped at 200 internally; cannot exceed available candle count either.
    assert out["lookback_candles"] <= 200


def test_get_chart_summary_no_engine_returns_error():
    a = FakeAgent_apex_tools(_sample_state(), {})  # no engines
    out = t.get_chart_summary(a, "BTC/USDC")
    assert "error" in out


# ───── compose_context_blob gating ─────


def test_compose_blob_chart_gated_on_allowlist():
    a = _agent()
    # Denied soul: chart and journal sections must not appear in blob
    denied = {"id": "stranger", "capabilities": {"tool_access": []}}
    blob = t.compose_context_blob(
        a, pair="BTC/USDC", soul=denied, include_chart=True, include_journal_tail=True
    )
    assert "[chart" not in blob
    assert "recent trades" not in blob
    assert "[journal:" not in blob

    # Granted soul: both sections present from memory
    granted = {
        "id": "apex",
        "capabilities": {"tool_access": ["get_chart_snapshot", "get_order_journal"]},
    }
    blob = t.compose_context_blob(
        a, pair="BTC/USDC", soul=granted, include_chart=True, include_journal_tail=True
    )
    assert "[chart BTC/USDC]" in blob
    assert "recent trades" in blob
    assert "source=memory" in blob


def test_compose_blob_respects_max_bytes():
    a = _agent()
    granted = {
        "id": "apex",
        "capabilities": {"tool_access": ["get_chart_snapshot", "get_order_journal"]},
    }
    blob = t.compose_context_blob(
        a,
        pair="BTC/USDC",
        max_bytes=200,
        soul=granted,
        include_chart=True,
        include_journal_tail=True,
    )
    assert len(blob.encode("utf-8")) <= 200


# ───── TOOL_REGISTRY ─────


# ───────────────────────────────────────────────────────────────
# v2.12.5 — journal-visibility patch
# ───────────────────────────────────────────────────────────────


def test_companion_respond_includes_journal_on_market_state_query():
    """Integration: market_state_query intent now injects the journal
    into the LIVE CONTEXT blob so companions can answer 'can you see
    my journal?' truthfully."""
    from hydra_companions.companion import Companion
    from hydra_companions.compiler import load_all_souls

    class _StubProvider:
        def __init__(self):
            self.last_messages = None

        def call(self, *, provider, model_id, system, messages, max_tokens, temperature):
            self.last_messages = messages
            from hydra_companions.providers import ProviderResponse

            return ProviderResponse(
                provider=provider,
                model_id=model_id,
                text="ok",
                tokens_in=1,
                tokens_out=1,
                cost_usd=0.0,
                error=None,
            )

    class _StubClassifier:
        def classify(self, text):
            from hydra_companions.intent_classifier import IntentResult

            return IntentResult(intent="market_state_query", confidence=0.9, method="heuristic")

    from hydra_companions.router import Router

    souls = load_all_souls()
    comp = Companion(
        soul=souls["apex"],
        agent=_agent(),
        router=Router(),
        classifier=_StubClassifier(),
        provider=_StubProvider(),
        user_id="test_journal_visibility",
    )
    comp.respond("can you see my order journal?")
    last_user_msg = comp.provider.last_messages[-1]["content"]
    assert "LIVE CONTEXT" in last_user_msg
    assert "recent trades" in last_user_msg or "[journal:" in last_user_msg, (
        f"journal section missing from market_state_query blob: {last_user_msg!r}"
    )
    # Clean up the transcript file this test creates.
    try:
        comp._transcript_path.unlink()
    except Exception:
        pass


def test_unmatched_question_defaults_to_market():
    c = IntentClassifier()
    r = c.classify("where did the dog run?")
    assert r.intent == "market_state_query"
    assert r.confidence == 0.55

    r2 = c.classify("the clouds look grey today")
    assert r2.intent == "small_talk"
    assert r2.method == "default"
