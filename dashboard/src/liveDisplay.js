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

/** First-run card: enter the unconfirmed local account, then claim it. */
export function showLocalDefaultEntry(setupPending) {
  return setupPending === true;
}

/** Confirmed machine: list profiles, reset, and add a non-admin user. */
export function showSavedProfiles(setupPending) {
  return setupPending === false;
}

/**
 * Choosing a saved profile fills the username and never a password.
 * The browser password manager fills the password from autocomplete.
 */
export function profileSelection(name) {
  return {
    username: typeof name === "string" ? name : "",
    password: "",
  };
}

/** autocomplete tokens. Sign-in is the current password; the others are new. */
export function loginAutocomplete(card) {
  if (card === "signin") {
    return { username: "username", password: "current-password" };
  }
  return { username: "username", password: "new-password", confirm: "new-password" };
}

/** Empty string means the new password can be sent. */
export function resetPasswordProblem(password, confirm) {
  if (typeof password !== "string" || typeof confirm !== "string" || !password || !confirm) {
    return "Enter a new password and confirm it.";
  }
  if (password !== confirm) return "Passwords do not match.";
  if (password.length < 8) return "Password must be at least 8 characters";
  if (new TextEncoder().encode(password).length > 72) return "Password must be at most 72 bytes";
  return "";
}

/** A reset never signs the operator in, even if a token came back. */
export function resetPasswordAck(msg) {
  const setupPending = !!(msg && (msg.code === "setup_pending" || msg.setup_pending === true));
  if (msg && msg.success === true) {
    const notice = typeof msg.message === "string" && msg.message.trim()
      ? msg.message.trim()
      : "Password updated. Sign in with the new password.";
    return { loggedIn: false, notice, error: "", setupPending: false };
  }
  const error = msg && typeof msg.error === "string" && msg.error
    ? msg.error
    : "Could not reset the password.";
  return { loggedIn: false, notice: "", error, setupPending };
}

/** Creating a user does not sign them in and does not carry a password. */
export function createUserAck(msg) {
  const setupPending = !!(msg && (msg.code === "setup_pending" || msg.setup_pending === true));
  if (msg && msg.success === true && !msg.password && !msg.password_hash) {
    const notice = typeof msg.message === "string" && msg.message.trim()
      ? msg.message.trim()
      : "Account saved. Sign in with that username and password.";
    return { loggedIn: false, notice, error: "", setupPending: false };
  }
  const error = msg && typeof msg.error === "string" && msg.error
    ? msg.error
    : "Could not create the account.";
  return { loggedIn: false, notice: "", error, setupPending };
}

/**
 * Page-load or profile pick may reuse the JWT already in the browser.
 * A password on the message is ignored. No second secret is stored.
 */
export function resumeMayUseStoredToken(msg) {
  if (!msg || msg.success !== true) return false;
  if (msg.password || msg.password_hash) return false;
  return true;
}

/** Usernames only. Drop anything that is not a plain name. */
export function profileNames(msg) {
  if (!msg || msg.success !== true || !Array.isArray(msg.profiles)) return [];
  return msg.profiles.filter((name) => typeof name === "string" && name.trim() === name && name.length > 0);
}

// ─── Agent WebSocket endpoints (H2, v2.36.0) ───────────────────────────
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

/** The engine on screen: demo wins, then paper, otherwise live. Null with no state. */
export function engineModeOf(state) {
  if (!state || typeof state !== "object") return null;
  if (state.demo) return "demo";
  if (state.paper) return "paper";
  return "live";
}

/**
 * Segments for the mode switch. Live stays visible while it is the engine
 * on screen, so a non-admin can see it and leave it. They cannot select it
 * from paper or demo.
 */
export function modeToggleOrder(role, current) {
  const offered = new Set(launchModesFor(role));
  if (current === "live" || current === "paper" || current === "demo") offered.add(current);
  return ["live", "paper", "demo"].filter((m) => offered.has(m));
}

/**
 * What the mode switch should do.
 *
 * `current` is the engine on screen. `hostMode` is the engine on the main
 * port. `followingChild` means the socket is an engine Settings started.
 * Choosing the host follows that process. It does not start a second writer
 * on the same snapshot and journal.
 */
export function modeSwitchPlan({ current, target, hostMode, followingChild, canLive, engineNotYours }) {
  if (target !== "live" && target !== "paper" && target !== "demo") {
    return { action: "deny", reason: "Choose live, paper or demo." };
  }
  if (target === "live" && !canLive) {
    return { action: "deny", reason: "Only an admin can switch to live." };
  }
  if (!current) {
    if (followingChild && (hostMode === target || (target === "live" && hostMode == null))) {
      return { action: "follow-host", stopChild: true, target };
    }
    if (engineNotYours && !followingChild) {
      return { action: "start", target };
    }
    return { action: "deny", reason: "Wait until the engine connects, then switch." };
  }
  if (target === current) return { action: "stay" };
  const hostKnown = hostMode === "live" || hostMode === "paper" || hostMode === "demo";
  if ((hostKnown && hostMode === target) || (followingChild && target === "live" && !hostKnown)) {
    return { action: "follow-host", stopChild: !!followingChild, target };
  }
  if (followingChild) return { action: "replace", target };
  return { action: "start", target };
}

/** Modes offered on the login screen. The server still refuses live for a non-admin. */
export function loginModeOrder() {
  return ["live", "paper", "demo"];
}

/** Login toggle default: the engine already running, otherwise paper. */
export function loginModeDefault(engineMode) {
  if (engineMode === "live" || engineMode === "paper" || engineMode === "demo") return engineMode;
  return "paper";
}

/** One line under the login mode toggle. */
export function loginModeHint(mode, hostMode) {
  const stays = hostMode === "live" && mode !== "live"
    ? " The live engine on this machine keeps running."
    : "";
  if (mode === "live") {
    return "Live places real limit orders on Kraken. An admin confirms after sign-in.";
  }
  if (mode === "paper") {
    return "Paper shows this Kraken account and simulates fills. No real money." + stays;
  }
  return "Demo uses synthetic prices. No exchange account." + stays;
}

/** Account-panel error. Empty when the last read succeeded. */
export function accountPanelNotice(status) {
  if (!status || status.ok === true) return "";
  return typeof status.message === "string" ? status.message.trim() : "";
}

/** Confirm-dialog copy for a plan from `modeSwitchPlan`. */
export function modeConfirmCopy(target, plan, hostMode) {
  const stop = !!(plan && (plan.action === "replace" || plan.stopChild));
  const tail = stop
    ? " The engine started from this dashboard shuts down first."
    : "";
  const liveStays = hostMode === "live" && target !== "live"
    ? " The live engine on this machine keeps running."
    : "";
  if (plan && plan.action === "follow-host") {
    if (hostMode === "live") {
      return {
        title: "Switch to LIVE",
        body: "Follow the live engine already running on this machine. It places real limit orders on Kraken." + tail,
        confirm: "Switch to LIVE",
      };
    }
    if (hostMode === "paper") {
      return {
        title: "Switch to PAPER",
        body: "Follow the paper engine already running on this machine. Simulated fills, no real orders." + tail,
        confirm: "Switch to PAPER",
      };
    }
    if (hostMode === "demo") {
      return {
        title: "Switch to DEMO",
        body: "Follow the demo engine already running on this machine. Synthetic prices, nothing saved." + tail,
        confirm: "Switch to DEMO",
      };
    }
    return {
      title: "Back to the main engine",
      body: "Follow the engine on the main port." + tail,
      confirm: "Follow main engine",
    };
  }
  if (target === "live") {
    return {
      title: "Switch to LIVE",
      body: "Start the live engine for this account. It places real limit orders on Kraken." + tail,
      confirm: "Switch to LIVE",
    };
  }
  if (target === "paper") {
    return {
      title: "Switch to PAPER",
        body: "Paper shows this Kraken account and uses Kraken prices with simulated fills. No real money." + liveStays + tail,
      confirm: "Switch to PAPER",
    };
  }
  return {
    title: "Switch to DEMO",
      body: "Demo uses synthetic prices and fills. No keys, no orders, nothing saved." + liveStays + tail,
    confirm: "Switch to DEMO",
  };
}

// ─── Research Lab (M9, L9; v2.36.0) ────────────────────────────────────

export const DEFAULT_LAB_PAIRS = ["BTC/USD", "ETH/USD"];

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

// ─── AI chip (L7, v2.36.0) ─────────────────────────────────────────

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

// ─── Signals on a flat spot book (L5, v2.36.0) ────────────────────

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

// ─── Number formats (L4, v2.36.0) ─────────────────────────────────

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

// ─── Settings surface helpers ─────────────────────────────────────

export const SETTINGS_SECTIONS = ["trading", "exchanges", "ai", "account"];

/** Which Settings section opens first. Explicit request wins, then missing keys. */
export function defaultSettingsSection(keysStatus, requested = "") {
  if (SETTINGS_SECTIONS.includes(requested)) return requested;
  if (keysStatus && keysStatus !== "ready") return "exchanges";
  return "trading";
}

/**
 * Status pill for the Kraken card in Settings:
 *   tone: "accent" | "warn" | "danger" | "blue" | "muted"
 */
export function krakenKeyBadge(keysStatus, balanceStatus, engineMode) {
  if (engineMode === "demo") return { label: "Not used in demo", tone: "muted" };
  if (keysStatus === "unreadable") return { label: "Unreadable", tone: "danger" };
  if (keysStatus === "missing") return { label: "Not set", tone: "warn" };
  if (balanceStatus && balanceStatus.ok) return { label: "Connected", tone: "accent" };
  if (balanceStatus && balanceStatus.message) return { label: "Check key", tone: "warn" };
  if (keysStatus === "ready") return { label: "Saved", tone: "blue" };
  return { label: "Checking…", tone: "muted" };
}

/** Read the `sub` username from a JWT payload without validating the signature. */
export function jwtSubject(token) {
  if (typeof token !== "string") return "";
  const parts = token.split(".");
  if (parts.length < 2 || !parts[1]) return "";
  try {
    const b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const pad = b64.length % 4 === 0 ? "" : "=".repeat(4 - (b64.length % 4));
    const bin = atob(b64 + pad);
    const bytes = Uint8Array.from(bin, (ch) => ch.charCodeAt(0));
    const json = new TextDecoder("utf-8").decode(bytes);
    const parsed = JSON.parse(json);
    return typeof parsed?.sub === "string" ? parsed.sub : "";
  } catch {
    return "";
  }
}

/** Only saving Kraken credentials clears the Kraken missing/unreadable key nag. */
export function shouldClearKrakenKeyStatus(exchange) {
  return String(exchange || "").toLowerCase() === "kraken";
}

/** Server trading_prefs → the one dial, clamped to what the server accepts. */
export function normalizeTradingPrefs(raw) {
  const value = raw?.position_cap_pct;
  const n = typeof value === "number" && Number.isFinite(value) ? value : 40;
  return { position_cap_pct: Math.min(95, Math.max(10, n)) };
}

// [cap %, yearly return %, worst drawdown %]: research/EVIDENCE.md, "Position cap".
const CAP_HISTORY = [
  [0, 0, 0],
  [30, 6.4, 9.3],
  [40, 8.4, 12.2],
  [60, 12.3, 17.7],
  [80, 16.2, 22.9],
  [100, 19.6, 27.7],
];

/** What a position cap did in the 2018–2026 backtest, interpolated and rounded. */
export function positionCapHistory(cap) {
  const c = Math.min(100, Math.max(0, Number(cap) || 0));
  const hi = CAP_HISTORY.findIndex(([x]) => x >= c);
  const [x1, r1, d1] = CAP_HISTORY[hi];
  const [x0, r0, d0] = CAP_HISTORY[Math.max(0, hi - 1)];
  const t = x1 === x0 ? 0 : (c - x0) / (x1 - x0);
  return { cagr: Math.round(r0 + t * (r1 - r0)), drawdown: Math.round(d0 + t * (d1 - d0)) };
}

/** Plain words for the daily plan: what the next completed close would do. */
export function trendPlanLines(overlay, fmt) {
  const plan = overlay?.plan;
  if (!plan) return [];
  const pct = (x) => `${((Number(x) || 0) * 100).toFixed(0)}%`;
  const held = overlay.exposure > 0;
  const lines = [];
  if (held && typeof plan.exit_below === "number") {
    lines.push(`Sells all if the day closes at or below ${fmt(plan.exit_below)}`);
  } else if (!held && typeof plan.enter_above === "number") {
    lines.push(`Buys if the day closes above ${fmt(plan.enter_above)}`);
  }
  lines.push(`Invested ${pct(overlay.exposure)} · target ${pct(overlay.target_exposure)}`);
  if (typeof plan.next_resize_day === "number") {
    lines.push(`Next re-size ${new Date(plan.next_resize_day * 86400e3).toISOString().slice(0, 10)}`);
  }
  return lines;
}

/** Pair header badge for the daily trend overlay filter (SMA200 / EMA20x100 / Donchian). */
export function trendOverlayBadge(overlay) {
  if (!overlay || typeof overlay !== "object") return null;
  if (overlay.enabled === false) {
    return { label: "DAILY OFF", tone: "muted", detail: "Daily trend is off (HYDRA_TREND_OVERLAY=0). The unproven hourly engine is trading." };
  }
  const scoreTxt = typeof overlay.score === "number" ? `score ${overlay.score.toFixed(2)}` : "";
  if (overlay.long === true) {
    const vm = typeof overlay.vol_mult === "number" && overlay.vol_mult < 0.995
      ? ` · ${overlay.vol_mult.toFixed(2)}×`
      : "";
    return {
      label: `DAILY LONG${vm}`,
      tone: "buy",
      detail: `Daily trend is LONG (${scoreTxt || "≥ 0.60"}): hold a position. Volatility scales it to ${(overlay.vol_mult ?? 1).toFixed(2)}× the cap.`,
    };
  }
  if (overlay.long === false) {
    return {
      label: "DAILY FLAT",
      tone: "warn",
      detail: `Daily trend is FLAT (${scoreTxt || "< 0.60"}): hold cash.`,
    };
  }
  return {
    label: "DAILY WARMUP",
    tone: "muted",
    detail: "Needs 210 completed daily closes. No entries until then.",
  };
}
