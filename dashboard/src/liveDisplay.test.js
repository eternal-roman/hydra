import assert from "node:assert/strict";
import { test } from "node:test";
import {
  aiChipLabel,
  defaultSettingsSection,
  displaySignal,
  fmtInd,
  fmtPrice,
  isTradingPrefsDirty,
  jwtSubject,
  krakenKeyBadge,
  normalizeTradingPrefs,
  shouldClearKrakenKeyStatus,
  AGENT_SWITCH_MAX_FAILURES,
  DEFAULT_LAB_PAIRS,
  engineBelongsToOther,
  labHasHistory,
  labPairs,
  labRunSettled,
  currentDrawdownPct,
  deadManCell,
  finitePct,
  accountPanelNotice,
  engineModeOf,
  loginModeDefault,
  loginModeHint,
  loginModeOrder,
  launchModesFor,
  modeConfirmCopy,
  modeSwitchPlan,
  modeToggleOrder,
  LEGACY_WS_TOKEN_URL,
  reduceAuthAck,
  sessionUserMissing,
  setupIsPending,
  showLocalDefaultEntry,
  showSavedProfiles,
  profileSelection,
  loginAutocomplete,
  resetPasswordProblem,
  resetPasswordAck,
  createUserAck,
  resumeMayUseStoredToken,
  profileNames,
  shouldApplyLiveState,
  shouldRevertAgentUrl,
  tokenUrlsFor,
  TRADABLE_FALSE_TITLE,
  drawdownLimitCell,
  trendOverlayBadge,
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

test("dead-man copy is off in paper or demo and refreshed every tick live", () => {
  assert.deepEqual(deadManCell({ paper: true }), { text: "Off (paper)", neutral: true });
  assert.deepEqual(deadManCell({ demo: true }), { text: "Off (demo)", neutral: true });
  assert.equal(deadManCell({ demo: true, paper: true }).text, "Off (demo)");
  const live = deadManCell({ paper: false, demo: false });
  assert.equal(live.neutral, false);
  assert.equal(live.text, "Refreshed every tick");
});

test("untradable copy says entries are blocked and exits are allowed", () => {
  assert.match(TRADABLE_FALSE_TITLE, /entries blocked/i);
  assert.match(TRADABLE_FALSE_TITLE, /exits/i);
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
  assert.equal(showLocalDefaultEntry(true), true);
  assert.equal(showLocalDefaultEntry(false), false);
  assert.equal(showLocalDefaultEntry(null), false);
  assert.equal(showSavedProfiles(false), true);
  assert.equal(showSavedProfiles(true), false);
});

test("a saved profile fills the username and never a password", () => {
  assert.deepEqual(profileSelection("eternal-roman"), { username: "eternal-roman", password: "" });
  assert.deepEqual(profileSelection(""), { username: "", password: "" });
  assert.deepEqual(profileSelection(null), { username: "", password: "" });
  assert.deepEqual(loginAutocomplete("signin"), {
    username: "username",
    password: "current-password",
  });
  assert.equal(loginAutocomplete("create").password, "new-password");
  assert.equal(loginAutocomplete("reset").confirm, "new-password");
  assert.deepEqual(profileNames({ success: true, profiles: ["bob", "op"] }), ["bob", "op"]);
  assert.deepEqual(profileNames({ success: true, profiles: ["bob", { password: "x" }, ""] }), ["bob"]);
  assert.deepEqual(profileNames({ success: false, profiles: ["bob"] }), []);
  assert.deepEqual(profileNames(null), []);
});

test("reset and create do not sign in, and a session is reused only when valid", () => {
  assert.equal(resetPasswordProblem("short", "short"), "Password must be at least 8 characters");
  assert.equal(resetPasswordProblem("long-enough", "other-value"), "Passwords do not match.");
  assert.equal(resetPasswordProblem("long-enough", "long-enough"), "");
  assert.equal(resetPasswordProblem("é".repeat(37), "é".repeat(37)), "Password must be at most 72 bytes");
  const reset = resetPasswordAck({ success: true, token: "should-not-enter", message: "Password updated. Sign in with the new password." });
  assert.equal(reset.loggedIn, false);
  assert.match(reset.notice, /Sign in/);
  assert.equal(resetPasswordAck({ success: false, error: "No account with that username." }).error, "No account with that username.");
  assert.equal(resetPasswordAck({ code: "setup_pending", error: "Confirm setup" }).setupPending, true);
  const created = createUserAck({ success: true, token: "nope", role: "user", message: "Account saved. Sign in with that username and password." });
  assert.equal(created.loggedIn, false);
  assert.equal(created.notice.length > 0, true);
  assert.equal(createUserAck({ success: true, password: "secret-pass" }).loggedIn, false);
  assert.equal(createUserAck({ success: true, password: "secret-pass" }).error.length > 0, true);
  assert.equal(resumeMayUseStoredToken({ success: true, user: { username: "op", role: "admin" } }), true);
  assert.equal(resumeMayUseStoredToken({ success: true, password: "secret-pass" }), false);
  assert.equal(resumeMayUseStoredToken({ success: false }), false);
  assert.equal(resumeMayUseStoredToken(null), false);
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

test("engine mode reads demo, then paper, otherwise live", () => {
  assert.equal(engineModeOf(null), null);
  assert.equal(engineModeOf({}), "live");
  assert.equal(engineModeOf({ paper: true }), "paper");
  assert.equal(engineModeOf({ demo: true, paper: true }), "demo");
});

test("login offers every mode and defaults to the running engine", () => {
  assert.deepEqual(loginModeOrder(), ["live", "paper", "demo"]);
  assert.equal(loginModeDefault("live"), "live");
  assert.equal(loginModeDefault("paper"), "paper");
  assert.equal(loginModeDefault("demo"), "demo");
  assert.equal(loginModeDefault(null), "paper");
  assert.match(loginModeHint("live", "live"), /real limit orders/i);
  assert.match(loginModeHint("paper", "live"), /No real money/);
  assert.match(loginModeHint("paper", "live"), /keeps running/i);
  assert.match(loginModeHint("demo", "paper"), /No exchange account/);
  assert.equal(accountPanelNotice({ ok: true, message: "stale" }), "");
  assert.match(accountPanelNotice({ ok: false, message: "Kraken rejected the API key." }), /rejected/i);
  assert.equal(accountPanelNotice(null), "");
});

test("the mode switch shows live while it is on screen", () => {
  assert.deepEqual(modeToggleOrder("admin", "paper"), ["live", "paper", "demo"]);
  assert.deepEqual(modeToggleOrder("user", "live"), ["live", "paper", "demo"]);
  assert.deepEqual(modeToggleOrder("user", "paper"), ["paper", "demo"]);
});

test("choosing the attached engine follows it and does not start another", () => {
  const onLive = { current: "live", hostMode: "live", followingChild: false, canLive: true };
  assert.equal(modeSwitchPlan({ ...onLive, target: "live" }).action, "stay");
  assert.equal(modeSwitchPlan({ ...onLive, target: "paper" }).action, "start");
  const onPaperChild = { current: "paper", hostMode: "live", followingChild: true, canLive: true };
  const back = modeSwitchPlan({ ...onPaperChild, target: "live" });
  assert.equal(back.action, "follow-host");
  assert.equal(back.stopChild, true);
  assert.equal(modeSwitchPlan({ ...onPaperChild, target: "demo" }).action, "replace");
  assert.equal(modeSwitchPlan({ ...onPaperChild, target: "paper" }).action, "stay");
  const unknownHost = modeSwitchPlan({
    current: "paper", target: "live", hostMode: null, followingChild: true, canLive: true,
  });
  assert.equal(unknownHost.action, "follow-host");
  assert.equal(modeSwitchPlan({
    current: "paper", target: "live", hostMode: "paper", followingChild: false, canLive: false,
  }).action, "deny");
  assert.equal(modeSwitchPlan({
    current: null, target: "paper", hostMode: "live", followingChild: false, canLive: true,
  }).action, "deny");
  const copy = modeConfirmCopy("live", back, "live");
  assert.match(copy.body, /already running/i);
  assert.match(copy.body, /real limit orders/i);
  assert.doesNotMatch(copy.body, /Start the live engine/);
  const fresh = modeConfirmCopy("live", { action: "start", target: "live" }, "paper");
  assert.match(fresh.body, /Start the live engine/);
  const paper = modeConfirmCopy("paper", { action: "start", target: "paper" }, "live");
  assert.match(paper.body, /keeps running/i);
  assert.match(paper.body, /No real money/);
});

test("the Lab lists the running pairs and falls back to DEFAULT_LAB_PAIRS", () => {
  assert.deepEqual(labPairs(["BTC/USD", "ETH/USD", "BTC/USD"]), ["BTC/USD", "ETH/USD"]);
  assert.deepEqual(labPairs([]), DEFAULT_LAB_PAIRS);
  assert.deepEqual(labPairs(null), DEFAULT_LAB_PAIRS);
  assert.deepEqual(labPairs(undefined), DEFAULT_LAB_PAIRS);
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

test("Settings defaults to exchanges when keys are missing, else trading, and honors explicit section", () => {
  assert.equal(defaultSettingsSection(""), "trading");
  assert.equal(defaultSettingsSection("ready"), "trading");
  assert.equal(defaultSettingsSection("missing"), "exchanges");
  assert.equal(defaultSettingsSection("unreadable"), "exchanges");
  assert.equal(defaultSettingsSection("missing", "ai"), "ai");
  assert.equal(defaultSettingsSection("ready", "unknown"), "trading");
});

test("Kraken key badge reflects demo, missing/unreadable, connected, saved, or checking", () => {
  assert.equal(krakenKeyBadge("missing", null, "demo").label, "Not used in demo");
  assert.equal(krakenKeyBadge("unreadable", null, "live").tone, "danger");
  assert.equal(krakenKeyBadge("missing", null, "live").tone, "warn");
  assert.equal(krakenKeyBadge("", { ok: true }, "live").label, "Connected");
  assert.equal(krakenKeyBadge("", { ok: false, message: "lockout" }, "live").label, "Check key");
  assert.equal(krakenKeyBadge("ready", null, "live").label, "Saved");
  assert.equal(krakenKeyBadge("", null, "live").label, "Checking…");
  assert.equal(krakenKeyBadge("", null, "live").tone, "muted");
});

test("jwtSubject extracts sub safely and returns empty string on invalid tokens", () => {
  const b64 = btoa(JSON.stringify({ sub: "eternal-roman", role: "admin" }))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/, "");
  assert.equal(jwtSubject(`hdr.${b64}.sig`), "eternal-roman");
  assert.equal(jwtSubject("not-a-jwt"), "");
  assert.equal(jwtSubject(null), "");
});

test("only saving Kraken credentials clears Kraken missing-key status", () => {
  assert.equal(shouldClearKrakenKeyStatus("kraken"), true);
  assert.equal(shouldClearKrakenKeyStatus("coinbase"), false);
  assert.equal(shouldClearKrakenKeyStatus("anthropic"), false);
  assert.equal(shouldClearKrakenKeyStatus(""), false);
});

test("normalizeTradingPrefs preserves valid decimals and clamps out-of-range limits", () => {
  assert.deepEqual(normalizeTradingPrefs(null), {
    cancel_orders_on_exit: false,
    drawdown_limit_pct: null,
  });
  assert.deepEqual(
    normalizeTradingPrefs({ cancel_orders_on_exit: true, drawdown_limit_pct: 12.5 }),
    { cancel_orders_on_exit: true, drawdown_limit_pct: 12.5 },
  );
  assert.deepEqual(
    normalizeTradingPrefs({ cancel_orders_on_exit: false, drawdown_limit_pct: 0 }),
    { cancel_orders_on_exit: false, drawdown_limit_pct: null },
  );
  assert.deepEqual(
    normalizeTradingPrefs({ cancel_orders_on_exit: false, drawdown_limit_pct: 80 }),
    { cancel_orders_on_exit: false, drawdown_limit_pct: 50 },
  );
  assert.deepEqual(
    normalizeTradingPrefs({ cancel_orders_on_exit: false, drawdown_limit_pct: 2 }),
    { cancel_orders_on_exit: false, drawdown_limit_pct: 5 },
  );
  assert.deepEqual(
    normalizeTradingPrefs({ cancel_orders_on_exit: false, drawdown_limit_pct: true }),
    { cancel_orders_on_exit: false, drawdown_limit_pct: null },
  );
  assert.deepEqual(
    normalizeTradingPrefs({ cancel_orders_on_exit: false, drawdown_limit_pct: "" }),
    { cancel_orders_on_exit: false, drawdown_limit_pct: null },
  );
});

test("isTradingPrefsDirty detects cancel toggle, drawdown toggle, and limit edits", () => {
  const saved = { cancel_orders_on_exit: false, drawdown_limit_pct: 12.5 };
  assert.equal(isTradingPrefsDirty(saved, false, true, 12.5), false);
  assert.equal(isTradingPrefsDirty(saved, true, true, 12.5), true);
  assert.equal(isTradingPrefsDirty(saved, false, false, 12.5), true);
  assert.equal(isTradingPrefsDirty(saved, false, true, 15), true);
  assert.equal(isTradingPrefsDirty(null, false, false, 15), false);
  assert.equal(isTradingPrefsDirty(null, false, true, 15), true);
});

test("drawdownLimitCell reflects Settings prefs and never hardcodes 15%", () => {
  assert.deepEqual(drawdownLimitCell(null), { text: "Off", active: false });
  assert.deepEqual(drawdownLimitCell({ drawdown_limit_pct: null }), { text: "Off", active: false });
  assert.deepEqual(drawdownLimitCell({ drawdown_limit_pct: 25 }), { text: "25% DD", active: true });
  assert.deepEqual(drawdownLimitCell({ drawdown_limit_pct: 12.5 }), { text: "12.5% DD", active: true });
});

test("trendOverlayBadge reflects long, vol-scaled long, flat, warmup, and off states", () => {
  assert.equal(trendOverlayBadge(null), null);
  assert.equal(trendOverlayBadge({ enabled: false, score: 0.8, long: null, vol_mult: 1 }).label, "DAILY OFF");
  assert.equal(trendOverlayBadge({ enabled: true, score: 0.8, long: true, vol_mult: 1.0 }).label, "DAILY LONG");
  assert.equal(trendOverlayBadge({ enabled: true, score: 0.8, long: true, vol_mult: 0.996 }).label, "DAILY LONG");
  assert.equal(trendOverlayBadge({ enabled: true, score: 1.0, long: true, vol_mult: 0.65 }).label, "DAILY LONG · 0.65×");
  assert.equal(trendOverlayBadge({ enabled: true, score: null, long: true, vol_mult: null }).label, "DAILY LONG");
  assert.equal(trendOverlayBadge({ enabled: true, score: 0.2, long: false, vol_mult: 1.0 }).label, "DAILY FLAT");
  assert.match(trendOverlayBadge({ enabled: true, score: null, long: false }).detail, /< 0\.60/);
  assert.equal(trendOverlayBadge({ enabled: true, score: null, long: null, vol_mult: 1.0 }).label, "DAILY WARMUP");
});

test("modeSwitchPlan guards non-admin live before !current and unlocks engineNotYours starts", () => {
  assert.equal(
    modeSwitchPlan({ current: "paper", target: "bad", hostMode: "paper", followingChild: false, canLive: true }).action,
    "deny",
  );
  assert.deepEqual(
    modeSwitchPlan({ current: null, target: "live", hostMode: "live", followingChild: true, canLive: false }),
    { action: "deny", reason: "Only an admin can switch to live." },
  );
  assert.deepEqual(
    modeSwitchPlan({ current: null, target: "paper", hostMode: null, followingChild: false, canLive: false, engineNotYours: true }),
    { action: "start", target: "paper" },
  );
  assert.deepEqual(
    modeSwitchPlan({ current: null, target: "demo", hostMode: null, followingChild: false, canLive: false, engineNotYours: true }),
    { action: "start", target: "demo" },
  );
  assert.equal(
    modeSwitchPlan({ current: null, target: "live", hostMode: null, followingChild: false, canLive: false, engineNotYours: true }).action,
    "deny",
  );
});

test("modeConfirmCopy describes follow-host and replace accurately without claiming order cancels", () => {
  const replaceCopy = modeConfirmCopy("demo", { action: "replace", target: "demo" }, "live");
  assert.match(replaceCopy.body, /shuts down first/i);
  assert.doesNotMatch(replaceCopy.body, /cancels its resting orders/i);
  assert.equal(modeConfirmCopy("paper", { action: "follow-host", stopChild: true }, "paper").title, "Switch to PAPER");
  assert.equal(modeConfirmCopy("demo", { action: "follow-host", stopChild: true }, "demo").title, "Switch to DEMO");
  assert.equal(modeConfirmCopy("live", { action: "follow-host", stopChild: true }, null).title, "Back to the main engine");
});

test("jwtSubject handles base64url, UTF-8, non-string sub, and malformed payloads", () => {
  const mkJwt = (obj) => {
    const bytes = new TextEncoder().encode(JSON.stringify(obj));
    let bin = "";
    for (const b of bytes) bin += String.fromCharCode(b);
    const payload = btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    return `hdr.${payload}.sig`;
  };
  assert.equal(jwtSubject(mkJwt({ sub: "josé-admin" })), "josé-admin");
  assert.equal(jwtSubject(mkJwt({ sub: 12345 })), "");
  assert.equal(jwtSubject("a.!!!invalid!!!.c"), "");
});
