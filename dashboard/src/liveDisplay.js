/** Pure live-dashboard decisions. No DOM — node:test imports this directly. */

/** Current drawdown from the pair book. Null when equity or peak is missing. */
export function currentDrawdownPct(portfolio) {
  if (!portfolio || typeof portfolio !== "object") return null;
  const equity = portfolio.equity;
  const peak = portfolio.peak_equity;
  if (typeof equity !== "number" || !Number.isFinite(equity)) return null;
  if (typeof peak !== "number" || !Number.isFinite(peak) || !(peak > 0)) return null;
  return ((peak - equity) / peak) * 100;
}

/** Pass through a real finite percent. Do not coerce missing to 0. */
export function finitePct(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/**
 * Dead-man cell. Paper/demo do not arm cancel_after. Live only claims the
 * agent refreshes the switch every tick — not a per-order ack.
 */
export function deadManCell(state) {
  if (state?.demo) return { text: "Off (demo)", neutral: true };
  if (state?.paper) return { text: "Off (paper)", neutral: true };
  return { text: "Refreshed every tick", neutral: false };
}

export const TRADABLE_FALSE_TITLE =
  "Entries blocked: new buys are not placed. Exits (sells) are still allowed. Signals still feed cross-pair confluence.";

/** Live account frames apply only after this socket's auth_ack succeeded. */
export function shouldApplyLiveState(socketAuthed) {
  return socketAuthed === true;
}

/** auth_ack failure must drop any account state this socket already painted. */
export function reduceAuthAck(msg) {
  if (msg && msg.success) return { authed: true, clearLive: false };
  return { authed: false, clearLive: true };
}

/** H4: this engine belongs to another account; show Settings, no state. */
export function engineBelongsToOther(msg) {
  return !!(msg && msg.code === "engine_not_yours");
}

/** The signed-in user is gone from the auth DB. Return to the login screen. */
export function sessionUserMissing(msg) {
  return !!(msg && msg.code === "account_required");
}

/** Fresh install: the server says local setup is still open. Nothing else. */
export function setupIsPending(msg) {
  return msg?.setup_pending === true;
}

// ─── Agent WebSocket endpoints (H2, v2.35.1) ───────────────────────────
//
// Every agent writes hydra_ws_token_<port>.json; only the default port also
// writes the legacy hydra_ws_token.json. Fetching the legacy file for an
// agent on 8766 handed the dashboard the 8765 agent's token, so the switch
// to an agent started from Settings always failed auth after a reload.

export const DEFAULT_WS_PORT = "8765";
export const LEGACY_WS_TOKEN_URL = "/hydra_ws_token.json";
// Connection failures on a non-default agent URL before falling back to the
// default. The child binds within seconds; the reconnect backoff (3s, 6s,
// 12s, 24s) gives it about 45s instead of reverting on the first refusal.
export const AGENT_SWITCH_MAX_FAILURES = 5;

const LOOPBACK_WS_RE = /^wss?:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::(\d{1,5}))?(?:\/|$)/;

/** Port named by a loopback ws URL, as a string, or "" when it has none. */
export function wsPortOf(url) {
  if (typeof url !== "string") return "";
  const m = LOOPBACK_WS_RE.exec(url);
  return m && m[1] ? m[1] : "";
}

/** Token URLs to try for an agent URL, most specific first. */
export function tokenUrlsFor(url) {
  const port = wsPortOf(url);
  if (!port || port === DEFAULT_WS_PORT) return [LEGACY_WS_TOKEN_URL];
  return [`/hydra_ws_token_${port}.json`, LEGACY_WS_TOKEN_URL];
}

/** True when a failed connection to `url` should give up and revert. */
export function shouldRevertAgentUrl(url, defaultUrl, failures) {
  if (url === defaultUrl) return false;
  return failures >= AGENT_SWITCH_MAX_FAILURES;
}

/** Modes a role may start from Settings. Live is admin-only (H1). */
export function launchModesFor(role) {
  return role === "admin" ? ["paper", "demo", "live"] : ["paper", "demo"];
}

// ─── Research Lab (M9, L9; v2.35.2) ────────────────────────────────────

export const DEFAULT_LAB_PAIRS = ["BTC/USD", "ETH/USD", "ZEC/USD"];

/** Pairs the Lab offers: the ones this agent runs, else the default cores. */
export function labPairs(activePairs) {
  const list = Array.isArray(activePairs)
    ? activePairs.filter((p) => typeof p === "string" && p.includes("/"))
    : [];
  return list.length ? Array.from(new Set(list)) : DEFAULT_LAB_PAIRS.slice();
}

/**
 * Whether the store holds 1h bars for `pair`: true, false, or null when the
 * coverage reply has not arrived (do not block a run on an unknown).
 */
export function labHasHistory(coverageData, pair) {
  if (!coverageData || coverageData.success !== true || !Array.isArray(coverageData.data)) {
    return null;
  }
  return coverageData.data.some(
    (r) => r && r.pair === pair && r.grain_sec === 3600 && Number(r.candle_count) > 0,
  );
}

/** A Lab run is over: done, an error phase, or a refused request ack. */
export function labRunSettled(doneMsg, errorMsg, labResult) {
  return !!(doneMsg || errorMsg || (labResult && labResult.success === false));
}

// ─── AI chip (L7, v2.37 track) ─────────────────────────────────────────

const AI_LABELS = { anthropic: "Anthropic", xai: "xAI" };

/** Header chip text for the AI layer: brain, companions only, or off. */
export function aiChipLabel(state) {
  const brain = state && state.ai_brain;
  if (brain && brain.provider) {
    return `AI: ${AI_LABELS[brain.provider] || brain.provider}`;
  }
  const providers = (state && Array.isArray(state.ai_providers)) ? state.ai_providers : [];
  if (providers.length) return "AI: companions";
  return "AI: off";
}

// ─── Signals on a flat spot book (L5, v2.38 track) ────────────────────

/**
 * What a pair's signal should read. A SELL with nothing held cannot sell on
 * a spot book, so it reads "NO POSITION" (muted) instead of a red SELL every
 * tick. Everything else passes through.
 */
export function displaySignal(action, positionSize) {
  const a = action || "HOLD";
  const held = Number(positionSize) > 0;
  if (a === "SELL" && !held) return { label: "NO POSITION", flat: true, action: a };
  return { label: a, flat: false, action: a };
}

// ─── Number formats (L4, v2.38 track) ─────────────────────────────────

/** Prices: thousands separators from 1 up, more decimals below 1. */
export function fmtPrice(p, prefix = "$") {
  const n = Number(p);
  if (!Number.isFinite(n) || n === 0) return `${prefix}0`;
  const a = Math.abs(n);
  if (a < 0.001) return `${prefix}${n.toFixed(8)}`;
  if (a < 0.01) return `${prefix}${n.toFixed(6)}`;
  if (a < 1) return `${prefix}${n.toFixed(4)}`;
  return `${prefix}${n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/** Indicator values: 2 decimals from 1 up, 4 below; never six. */
export function fmtInd(v) {
  if (v === undefined || v === null || !Number.isFinite(Number(v))) return "—";
  const n = Number(v);
  if (Math.abs(n) >= 1) return n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return n.toFixed(4);
}
