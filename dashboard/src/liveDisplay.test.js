import assert from "node:assert/strict";
import { test } from "node:test";
import {
  aiChipLabel,
  displaySignal,
  fmtInd,
  fmtPrice,
  AGENT_SWITCH_MAX_FAILURES,
  DEFAULT_LAB_PAIRS,
  engineBelongsToOther,
  labHasHistory,
  labPairs,
  labRunSettled,
  currentDrawdownPct,
  deadManCell,
  finitePct,
  launchModesFor,
  LEGACY_WS_TOKEN_URL,
  reduceAuthAck,
  sessionUserMissing,
  setupIsPending,
  shouldApplyLiveState,
  shouldRevertAgentUrl,
  tokenUrlsFor,
  TRADABLE_FALSE_TITLE,
  wsPortOf,
} from "./liveDisplay.js";

test("current drawdown uses peak and equity, and does not invent a number", () => {
  assert.equal(currentDrawdownPct({ peak_equity: 100, equity: 80 }), 20);
  assert.equal(currentDrawdownPct({ peak_equity: 100, equity: 0 }), 100);
  assert.equal(currentDrawdownPct({ peak_equity: 100 }), null);
  assert.equal(currentDrawdownPct({ equity: 80 }), null);
  assert.equal(currentDrawdownPct({ peak_equity: 0, equity: 0 }), null);
  assert.equal(currentDrawdownPct(null), null);
  assert.equal(finitePct(undefined), null);
  assert.equal(finitePct(1.5), 1.5);
});

test("dead-man copy is off in paper or demo and does not claim a live ack", () => {
  assert.deepEqual(deadManCell({ paper: true }), { text: "Off (paper)", neutral: true });
  assert.deepEqual(deadManCell({ demo: true }), { text: "Off (demo)", neutral: true });
  assert.equal(deadManCell({ demo: true, paper: true }).text, "Off (demo)");
  const live = deadManCell({ paper: false, demo: false });
  assert.equal(live.neutral, false);
  assert.equal(live.text, "Refreshed every tick");
  assert.doesNotMatch(live.text, /active/i);
});

test("untradable copy says entries are blocked and exits are allowed", () => {
  assert.match(TRADABLE_FALSE_TITLE, /entries blocked/i);
  assert.match(TRADABLE_FALSE_TITLE, /exits/i);
  assert.doesNotMatch(TRADABLE_FALSE_TITLE, /orders won't be placed/i);
});

test("state frames wait for this socket's auth_ack, and failure clears live state", () => {
  assert.equal(shouldApplyLiveState(false), false);
  assert.equal(shouldApplyLiveState(undefined), false);
  assert.equal(shouldApplyLiveState(true), true);
  assert.deepEqual(reduceAuthAck({ success: true }), { authed: true, clearLive: false });
  assert.deepEqual(reduceAuthAck({ success: false }), { authed: false, clearLive: true });
  assert.deepEqual(reduceAuthAck({}), { authed: false, clearLive: true });
  assert.equal(sessionUserMissing({ code: "account_required" }), true);
  assert.equal(sessionUserMissing({ success: false, error: "auth_required" }), false);
  assert.equal(sessionUserMissing(null), false);
  assert.equal(setupIsPending({ setup_pending: true }), true);
  assert.equal(setupIsPending({ setup_pending: false, username: "x" }), false);
  assert.equal(setupIsPending({}), false);
  assert.equal(setupIsPending(null), false);
});

test("each agent port reads its own token file", () => {
  assert.equal(wsPortOf("ws://127.0.0.1:8766"), "8766");
  assert.equal(wsPortOf("ws://localhost"), "");
  assert.equal(wsPortOf("wss://[::1]:9000/feed"), "9000");
  assert.equal(wsPortOf("ws://evil.example:8766"), "");
  assert.equal(wsPortOf(null), "");
  assert.deepEqual(tokenUrlsFor("ws://127.0.0.1:8765"), [LEGACY_WS_TOKEN_URL]);
  assert.deepEqual(tokenUrlsFor("ws://127.0.0.1"), [LEGACY_WS_TOKEN_URL]);
  assert.deepEqual(tokenUrlsFor("ws://127.0.0.1:8766"), [
    "/hydra_ws_token_8766.json",
    LEGACY_WS_TOKEN_URL,
  ]);
});

test("a new agent gets several tries before the dashboard reverts", () => {
  const def = "ws://127.0.0.1:8765";
  assert.equal(shouldRevertAgentUrl(def, def, 99), false);
  assert.equal(shouldRevertAgentUrl("ws://127.0.0.1:8766", def, 1), false);
  assert.equal(
    shouldRevertAgentUrl("ws://127.0.0.1:8766", def, AGENT_SWITCH_MAX_FAILURES),
    true,
  );
});

test("only an admin is offered live", () => {
  assert.deepEqual(launchModesFor("admin"), ["paper", "demo", "live"]);
  assert.deepEqual(launchModesFor("user"), ["paper", "demo"]);
  assert.deepEqual(launchModesFor(""), ["paper", "demo"]);
});

test("the Lab lists the running pairs, not a hardcoded SOL triangle", () => {
  assert.deepEqual(labPairs(["BTC/USD", "ETH/USD", "BTC/USD"]), ["BTC/USD", "ETH/USD"]);
  assert.deepEqual(labPairs([]), DEFAULT_LAB_PAIRS);
  assert.deepEqual(labPairs(null), DEFAULT_LAB_PAIRS);
  assert.ok(!labPairs(undefined).includes("SOL/BTC"));
});

test("Run is blocked only when coverage says there is no 1h history", () => {
  assert.equal(labHasHistory(null, "BTC/USD"), null);
  assert.equal(labHasHistory({ success: false }, "BTC/USD"), null);
  assert.equal(labHasHistory({ success: true, data: [] }, "BTC/USD"), false);
  const cov = { success: true, data: [
    { pair: "BTC/USD", grain_sec: 3600, candle_count: 5000 },
    { pair: "ETH/USD", grain_sec: 86400, candle_count: 700 },
  ] };
  assert.equal(labHasHistory(cov, "BTC/USD"), true);
  assert.equal(labHasHistory(cov, "ETH/USD"), false);
});

test("a refused Lab request clears the in-flight state", () => {
  assert.equal(labRunSettled(null, null, { success: false, error: "no history for BTC/USD" }), true);
  assert.equal(labRunSettled(null, null, { success: true, job_id: "x" }), false);
  assert.equal(labRunSettled({ phase: "done" }, null, null), true);
  assert.equal(labRunSettled(null, { phase: "error" }, null), true);
  assert.equal(labRunSettled(null, null, null), false);
});

test("another account's engine is recognised, not treated as an auth glitch", () => {
  assert.equal(engineBelongsToOther({ success: false, code: "engine_not_yours" }), true);
  assert.equal(engineBelongsToOther({ success: false, error: "auth_required" }), false);
  assert.equal(engineBelongsToOther(null), false);
});

test("the AI chip says what is connected", () => {
  assert.equal(aiChipLabel({ ai_brain: { provider: "anthropic" } }), "AI: Anthropic");
  assert.equal(aiChipLabel({ ai_brain: null, ai_providers: ["xai"] }), "AI: companions");
  assert.equal(aiChipLabel({ ai_providers: [] }), "AI: off");
  assert.equal(aiChipLabel(null), "AI: off");
});

test("a SELL on a flat spot book reads NO POSITION", () => {
  assert.deepEqual(displaySignal("SELL", 0), { label: "NO POSITION", flat: true, action: "SELL" });
  assert.equal(displaySignal("SELL", 0.01).label, "SELL");
  assert.equal(displaySignal("BUY", 0).label, "BUY");
  assert.equal(displaySignal(undefined, 0).label, "HOLD");
});

test("prices and indicators use one format", () => {
  assert.equal(fmtPrice(1890), "$1,890.00");
  assert.equal(fmtPrice(75858.344), "$75,858.34");
  assert.equal(fmtPrice(0.5), "$0.5000");
  assert.equal(fmtPrice(0.00148, ""), "0.001480");
  assert.equal(fmtPrice(0), "$0");
  assert.equal(fmtInd(63.890719), "63.89");
  assert.equal(fmtInd(0.0123456), "0.0123");
  assert.equal(fmtInd(1234.5), "1,234.50");
  assert.equal(fmtInd(null), "—");
});
