import { useState, useEffect, useRef } from "react";
import { COLORS, heading, mono } from "../theme.js";
import {
  SETTINGS_SECTIONS,
  defaultSettingsSection,
  isTradingPrefsDirty,
  jwtSubject,
  krakenKeyBadge,
  normalizeTradingPrefs,
  shouldClearKrakenKeyStatus,
} from "../liveDisplay.js";

const DRAWDOWN_PRESETS = [10, 15, 20, 25, 35, 50];
const MCP_COMMAND = "python hydra_mcp.py --print-config";

const TONE_COLOR = {
  accent: COLORS.accent,
  warn: COLORS.warn,
  danger: COLORS.danger,
  blue: COLORS.blue,
  risk: COLORS.risk,
  muted: COLORS.textMuted,
};

function Pill({ label, tone = "muted" }) {
  const c = TONE_COLOR[tone] || COLORS.textMuted;
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        padding: "2px 8px",
        borderRadius: 999,
        fontSize: 11,
        fontFamily: mono,
        fontWeight: 600,
        letterSpacing: "0.04em",
        color: c,
        background: `${c}18`,
        border: `1px solid ${c}44`,
        whiteSpace: "nowrap",
      }}
    >
      {label}
    </span>
  );
}

function ToggleSwitch({ checked, onChange, label, disabled = false }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="hydra-switch"
      style={{ opacity: disabled ? 0.5 : 1 }}
    >
      <span className="hydra-switch-thumb" />
    </button>
  );
}

function Card({ title, subtitle, badge, children }) {
  return (
    <section
      style={{
        background: COLORS.panel,
        border: `1px solid ${COLORS.panelBorder}`,
        borderRadius: 8,
        padding: 18,
      }}
    >
      {(title || badge) && (
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "flex-start",
            gap: 12,
            marginBottom: subtitle ? 6 : 14,
            flexWrap: "wrap",
          }}
        >
          {title && (
            <h3
              style={{
                fontFamily: heading,
                fontSize: 16,
                fontWeight: 700,
                color: COLORS.text,
                margin: 0,
              }}
            >
              {title}
            </h3>
          )}
          {badge}
        </div>
      )}
      {subtitle && (
        <p
          style={{
            fontSize: 13,
            color: COLORS.textDim,
            lineHeight: 1.5,
            margin: "0 0 16px",
          }}
        >
          {subtitle}
        </p>
      )}
      {children}
    </section>
  );
}

function CollapsibleGuide({ title, open, onToggle, children }) {
  return (
    <div
      style={{
        background: COLORS.raised,
        border: `1px solid ${COLORS.panelBorder}`,
        borderRadius: 6,
        marginBottom: 16,
      }}
    >
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        style={{
          width: "100%",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 8,
          padding: "9px 12px",
          background: "transparent",
          border: "none",
          color: COLORS.textDim,
          fontSize: 12,
          fontFamily: mono,
          cursor: "pointer",
          textAlign: "left",
        }}
      >
        <span>{title}</span>
        <span style={{ color: COLORS.textMuted }}>{open ? "Hide" : "Show"}</span>
      </button>
      {open && (
        <div
          style={{
            padding: "0 12px 12px",
            borderTop: `1px solid ${COLORS.panelBorder}`,
            paddingTop: 10,
          }}
        >
          {children}
        </div>
      )}
    </div>
  );
}

const inputStyle = {
  width: "100%",
  background: COLORS.raised,
  border: `1px solid ${COLORS.panelBorder}`,
  borderRadius: 5,
  padding: "9px 12px",
  color: COLORS.text,
  fontSize: 13,
  outline: "none",
};

const labelStyle = {
  display: "block",
  fontSize: 12,
  fontWeight: 500,
  color: COLORS.textDim,
  marginBottom: 5,
};

function ActionButton({ onClick, disabled, tone = "accent", children, style = {} }) {
  const c = TONE_COLOR[tone] || COLORS.accent;
  const neutral = tone === "neutral";
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      style={{
        padding: "9px 16px",
        minHeight: 38,
        borderRadius: 5,
        fontSize: 13,
        fontWeight: 600,
        border: `1px solid ${neutral ? COLORS.panelBorder : `${c}55`}`,
        background: neutral ? COLORS.raised : `${c}22`,
        color: neutral ? COLORS.text : c,
        cursor: disabled ? "not-allowed" : "pointer",
        opacity: disabled ? 0.45 : 1,
        ...style,
      }}
    >
      {children}
    </button>
  );
}

export default function SettingsTab({
  wsSend,
  isAdmin = false,
  role = "",
  engineMode = null,
  switching = false,
  modeToggle = null,
  tradingPrefs = null,
  keysStatus = "",
  balanceStatus = null,
  aiProviders = [],
  aiBrain = null,
  jwtToken = "",
  initialSection = "",
  sectionRequest = null,
}) {
  const requestedSection = sectionRequest?.section || initialSection;
  const [section, setSection] = useState(() =>
    defaultSettingsSection(keysStatus, requestedSection),
  );
  const [status, setStatus] = useState(null);

  // Trading limits
  const [savedPrefs, setSavedPrefs] = useState(() => normalizeTradingPrefs(tradingPrefs));
  const [cancelOnExit, setCancelOnExit] = useState(() => savedPrefs.cancel_orders_on_exit);
  const [drawdownEnabled, setDrawdownEnabled] = useState(
    () => savedPrefs.drawdown_limit_pct !== null,
  );
  const [drawdownValue, setDrawdownValue] = useState(
    () => savedPrefs.drawdown_limit_pct ?? 15,
  );
  const [savingPrefs, setSavingPrefs] = useState(false);

  // Exchange keys
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [showKrakenSecret, setShowKrakenSecret] = useState(false);
  const [savingKraken, setSavingKraken] = useState(false);
  const [krakenGuideOpen, setKrakenGuideOpen] = useState(
    () => keysStatus === "missing" || keysStatus === "unreadable",
  );

  const [cbKey, setCbKey] = useState("");
  const [cbSecret, setCbSecret] = useState("");
  const [savingCoinbase, setSavingCoinbase] = useState(false);
  const [coinbaseGuideOpen, setCoinbaseGuideOpen] = useState(false);

  // AI & MCP
  const [aiKeys, setAiKeys] = useState({});
  const [savingAi, setSavingAi] = useState({});
  const [copiedMcp, setCopiedMcp] = useState(false);

  // Account
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [changingPassword, setChangingPassword] = useState(false);
  const [newUsername, setNewUsername] = useState("");
  const [newUserPassword, setNewUserPassword] = useState("");
  const [addingUser, setAddingUser] = useState(false);

  const timersRef = useRef({});
  const scheduleTimeout = (key, fn, ms = 8000) => {
    clearTimeout(timersRef.current[key]);
    timersRef.current[key] = setTimeout(() => {
      delete timersRef.current[key];
      fn();
    }, ms);
  };
  const clearTimer = (key) => {
    clearTimeout(timersRef.current[key]);
    delete timersRef.current[key];
  };

  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      Object.values(timers).forEach((id) => clearTimeout(id));
    };
  }, []);

  useEffect(() => {
    if (SETTINGS_SECTIONS.includes(requestedSection)) {
      setSection(requestedSection);
      setStatus(null);
    }
  }, [requestedSection, sectionRequest?.seq]);

  const prevSyncRef = useRef({
    engineMode,
    cancel: savedPrefs.cancel_orders_on_exit,
    drawdown: savedPrefs.drawdown_limit_pct,
  });
  const serverCancel = tradingPrefs?.cancel_orders_on_exit;
  const serverDrawdown = tradingPrefs?.drawdown_limit_pct;
  useEffect(() => {
    const prev = prevSyncRef.current;
    const modeChanged = prev.engineMode !== engineMode;
    if (!tradingPrefs) {
      prevSyncRef.current = { ...prev, engineMode };
      return;
    }
    const norm = normalizeTradingPrefs(tradingPrefs);
    const prefsChanged =
      prev.cancel !== norm.cancel_orders_on_exit ||
      prev.drawdown !== norm.drawdown_limit_pct;
    prevSyncRef.current = {
      engineMode,
      cancel: norm.cancel_orders_on_exit,
      drawdown: norm.drawdown_limit_pct,
    };
    if (!prefsChanged && !modeChanged) return;
    setSavedPrefs(norm);
    setCancelOnExit(norm.cancel_orders_on_exit);
    setDrawdownEnabled(norm.drawdown_limit_pct !== null);
    if (norm.drawdown_limit_pct !== null) setDrawdownValue(norm.drawdown_limit_pct);
  }, [tradingPrefs, serverCancel, serverDrawdown, engineMode]);

  useEffect(() => {
    const onSave = (ev) => {
      const msg = ev.detail || {};
      if (!msg.success && !msg.exchange) {
        clearTimer("kraken");
        clearTimer("coinbase");
        clearTimer("ai:anthropic");
        clearTimer("ai:xai");
        setSavingKraken(false);
        setSavingCoinbase(false);
        setSavingAi({});
        setStatus({ type: "error", msg: msg.error || "Save failed" });
        return;
      }
      if (msg.exchange === "anthropic" || msg.exchange === "xai") {
        clearTimer(`ai:${msg.exchange}`);
        setSavingAi((prev) => ({ ...prev, [msg.exchange]: false }));
        const label = msg.exchange === "anthropic" ? "Anthropic" : "xAI";
        if (msg.success) {
          setAiKeys((k) => ({ ...k, [msg.exchange]: "" }));
        }
        setStatus(
          msg.success
            ? {
                type: "success",
                msg: `${label} key saved (${msg.hint || "encrypted"}). Restart the agent to load it.`,
              }
            : { type: "error", msg: msg.error || `${label} key was not saved` },
        );
        return;
      }
      const exchange = msg.exchange === "coinbase" ? "coinbase" : "kraken";
      clearTimer(exchange);
      if (exchange === "coinbase") setSavingCoinbase(false);
      else setSavingKraken(false);
      if (msg.success) {
        const savedWhere =
          "Saved in the encrypted account store. Restart the agent to load it. Nothing was written to a file.";
        setStatus({
          type: "success",
          msg:
            exchange === "coinbase"
              ? `Coinbase view key saved. Hydra does not place Coinbase orders. ${savedWhere}`
              : `Kraken spot key saved. ${savedWhere}`,
        });
        if (exchange === "coinbase") {
          setCbKey("");
          setCbSecret("");
          setCoinbaseGuideOpen(false);
        } else {
          setApiKey("");
          setApiSecret("");
          setShowKrakenSecret(false);
          setKrakenGuideOpen(false);
        }
        if (shouldClearKrakenKeyStatus(exchange)) {
          try {
            window.dispatchEvent(
              new CustomEvent("hydra_keys_saved", { detail: { exchange } }),
            );
          } catch {
            /* ignore */
          }
        }
      } else {
        setStatus({ type: "error", msg: msg.error || "Save failed" });
      }
    };

    const onPassword = (ev) => {
      const msg = ev.detail || {};
      clearTimer("password");
      setChangingPassword(false);
      if (msg.success) {
        setCurrentPassword("");
        setNewPassword("");
        setStatus({ type: "success", msg: "Password updated on this machine." });
      } else {
        setStatus({ type: "error", msg: msg.error || "Password was not changed" });
      }
    };

    const onAddUser = (ev) => {
      const msg = ev.detail || {};
      clearTimer("addUser");
      setAddingUser(false);
      if (msg.success) {
        setNewUsername("");
        setNewUserPassword("");
        setStatus({
          type: "success",
          msg: `Account ${msg.username || ""} created. They can sign in with that username.`,
        });
      } else {
        setStatus({ type: "error", msg: msg.error || "Account was not added" });
      }
    };

    const onPrefs = (ev) => {
      const msg = ev.detail || {};
      clearTimer("prefs");
      setSavingPrefs(false);
      if (msg.success) {
        const norm = normalizeTradingPrefs(msg);
        prevSyncRef.current = {
          ...prevSyncRef.current,
          cancel: norm.cancel_orders_on_exit,
          drawdown: norm.drawdown_limit_pct,
        };
        setSavedPrefs(norm);
        setCancelOnExit(norm.cancel_orders_on_exit);
        setDrawdownEnabled(norm.drawdown_limit_pct !== null);
        if (norm.drawdown_limit_pct !== null) setDrawdownValue(norm.drawdown_limit_pct);
        const limitLabel = norm.drawdown_limit_pct ? `${norm.drawdown_limit_pct}%` : "off";
        const exitLabel = norm.cancel_orders_on_exit ? "on" : "off";
        setStatus({
          type: "success",
          msg: `Trading limits saved. Drawdown limit ${limitLabel}. Cancel on exit ${exitLabel}.`,
        });
      } else {
        setStatus({ type: "error", msg: msg.error || "Trading limits were not saved" });
      }
    };

    window.addEventListener("hydra_save_keys_ack", onSave);
    window.addEventListener("hydra_save_trading_prefs_ack", onPrefs);
    window.addEventListener("hydra_change_password_ack", onPassword);
    window.addEventListener("hydra_add_user_ack", onAddUser);
    return () => {
      window.removeEventListener("hydra_save_keys_ack", onSave);
      window.removeEventListener("hydra_save_trading_prefs_ack", onPrefs);
      window.removeEventListener("hydra_change_password_ack", onPassword);
      window.removeEventListener("hydra_add_user_ack", onAddUser);
    };
  }, []);

  const hasEngine = Boolean(engineMode);
  const draftDrawdown = drawdownEnabled ? drawdownValue : null;
  const prefsDirty = isTradingPrefsDirty(
    savedPrefs,
    cancelOnExit,
    drawdownEnabled,
    drawdownValue,
  );

  const handleResetTrading = () => {
    setCancelOnExit(savedPrefs.cancel_orders_on_exit);
    setDrawdownEnabled(savedPrefs.drawdown_limit_pct !== null);
    if (savedPrefs.drawdown_limit_pct !== null) setDrawdownValue(savedPrefs.drawdown_limit_pct);
    setStatus(null);
  };

  const handleSaveTrading = () => {
    if (!hasEngine) return;
    setSavingPrefs(true);
    setStatus(null);
    const ok = wsSend({
      type: "save_trading_prefs",
      cancel_orders_on_exit: cancelOnExit,
      drawdown_limit_pct: draftDrawdown,
    });
    if (!ok) {
      setSavingPrefs(false);
      setStatus({ type: "error", msg: "WebSocket not connected" });
      return;
    }
    scheduleTimeout("prefs", () => {
      setSavingPrefs((prev) => {
        if (prev) {
          setStatus({
            type: "error",
            msg: "No save_trading_prefs_ack within 8s — check WS auth/server",
          });
        }
        return false;
      });
    });
  };

  const handleSaveExchange = (exchange) => {
    const coinbase = exchange === "coinbase";
    const key = (coinbase ? cbKey : apiKey).trim();
    const secret = (coinbase ? cbSecret : apiSecret).trim();
    if (coinbase) setSavingCoinbase(true);
    else setSavingKraken(true);
    setStatus(null);
    const jwt = localStorage.getItem("hydra_jwt");
    const ok = wsSend({
      type: "save_keys",
      jwt,
      exchange: coinbase ? "coinbase" : "kraken",
      api_key: key,
      api_secret: secret,
    });
    if (!ok) {
      if (coinbase) setSavingCoinbase(false);
      else setSavingKraken(false);
      setStatus({ type: "error", msg: "WebSocket not connected" });
      return;
    }
    scheduleTimeout(exchange, () => {
      const settle = (prev) => {
        if (prev) {
          setStatus({
            type: "error",
            msg: "No save_keys_ack within 8s — check WS auth/server",
          });
        }
        return false;
      };
      if (coinbase) setSavingCoinbase(settle);
      else setSavingKraken(settle);
    });
  };

  const handleSaveAiKey = (provider) => {
    const key = (aiKeys[provider] || "").trim();
    if (!key) return;
    setSavingAi((prev) => ({ ...prev, [provider]: true }));
    setStatus(null);
    const ok = wsSend({
      type: "save_keys",
      jwt: localStorage.getItem("hydra_jwt"),
      exchange: provider,
      api_secret: key,
    });
    if (!ok) {
      setSavingAi((prev) => ({ ...prev, [provider]: false }));
      setStatus({ type: "error", msg: "WebSocket not connected" });
      return;
    }
    scheduleTimeout(`ai:${provider}`, () => {
      setSavingAi((prev) => {
        if (prev[provider]) {
          setStatus({
            type: "error",
            msg: "No save_keys_ack within 8s — check WS auth/server",
          });
        }
        return { ...prev, [provider]: false };
      });
    });
  };

  const handleChangePassword = () => {
    if (newPassword.length < 8) {
      setStatus({ type: "error", msg: "Password must be at least 8 characters." });
      return;
    }
    setChangingPassword(true);
    setStatus(null);
    const ok = wsSend({
      type: "change_password",
      current_password: currentPassword,
      new_password: newPassword,
    });
    if (!ok) {
      setChangingPassword(false);
      setStatus({ type: "error", msg: "WebSocket not connected" });
      return;
    }
    scheduleTimeout("password", () => {
      setChangingPassword((prev) => {
        if (prev) {
          setStatus({
            type: "error",
            msg: "No change_password_ack within 8s — check WS auth/server",
          });
        }
        return false;
      });
    });
  };

  const handleAddUser = () => {
    if (newUserPassword.length < 8) {
      setStatus({ type: "error", msg: "Password must be at least 8 characters." });
      return;
    }
    setAddingUser(true);
    setStatus(null);
    const ok = wsSend({
      type: "add_user",
      username: newUsername.trim(),
      password: newUserPassword,
    });
    if (!ok) {
      setAddingUser(false);
      setStatus({ type: "error", msg: "WebSocket not connected" });
      return;
    }
    scheduleTimeout("addUser", () => {
      setAddingUser((prev) => {
        if (prev) {
          setStatus({
            type: "error",
            msg: "No add_user_ack within 8s — check WS auth/server",
          });
        }
        return false;
      });
    });
  };

  const handleCopyMcp = async () => {
    try {
      await navigator.clipboard.writeText(MCP_COMMAND);
      setCopiedMcp(true);
      scheduleTimeout("mcpCopy", () => setCopiedMcp(false), 2000);
    } catch {
      setStatus({ type: "info", msg: `Run in your terminal: ${MCP_COMMAND}` });
    }
  };

  const krakenBadge = krakenKeyBadge(keysStatus, balanceStatus, engineMode);
  const connectedAi = Array.isArray(aiProviders) ? aiProviders : [];
  const username = jwtSubject(jwtToken);
  const roleLabel = isAdmin ? "admin" : role || "user";

  const modeSummary =
    engineMode === "live"
      ? "LIVE · real limit post-only orders on Kraken"
      : engineMode === "paper"
        ? "PAPER · live Kraken prices, simulated fills"
        : engineMode === "demo"
          ? "DEMO · synthetic market data, nothing saved"
          : "Waiting for engine state";

  const navItems = [
    {
      id: "trading",
      label: "Trading & Engine",
      meta: `${(engineMode || "—").toUpperCase()} · DD ${savedPrefs.drawdown_limit_pct ? `${savedPrefs.drawdown_limit_pct}%` : "Off"}`,
      tone: savedPrefs.drawdown_limit_pct ? "warn" : "muted",
    },
    {
      id: "exchanges",
      label: "Exchanges",
      meta: `Kraken: ${krakenBadge.label}`,
      tone: krakenBadge.tone,
    },
    {
      id: "ai",
      label: "AI & MCP",
      meta: connectedAi.length ? `${connectedAi.length} connected` : "Optional · Off",
      tone: connectedAi.length ? "risk" : "muted",
    },
    {
      id: "account",
      label: "Account",
      meta: username ? `${username} · ${roleLabel}` : roleLabel,
      tone: "muted",
    },
  ];

  const sectionMeta = {
    trading: {
      title: "Trading & Engine",
      desc: "Runtime mode, exit order behavior, and optional drawdown stop.",
      scope: { label: "Applies immediately", tone: "accent" },
    },
    exchanges: {
      title: "Exchanges",
      desc: "API keys are stored encrypted in the local account database, never in .env.",
      scope: { label: "Requires agent restart", tone: "warn" },
    },
    ai: {
      title: "AI & MCP",
      desc: "Optional brain and companion providers, or read-only MCP access for your own agent.",
      scope: { label: "Requires agent restart", tone: "warn" },
    },
    account: {
      title: "Account",
      desc: "Local sign-in credentials and user access for this machine.",
      scope: { label: "Local machine", tone: "muted" },
    },
  }[section];

  return (
    <div className="hydra-settings-shell">
      <nav
        aria-label="Settings sections"
        role="tablist"
        className="hydra-settings-nav"
      >
        {navItems.map((item) => {
          const active = section === item.id;
          const metaColor = TONE_COLOR[item.tone] || COLORS.textMuted;
          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => {
                setSection(item.id);
                setStatus(null);
              }}
              style={{
                display: "flex",
                flexDirection: "column",
                alignItems: "flex-start",
                gap: 3,
                padding: "10px 12px",
                borderRadius: 6,
                textAlign: "left",
                cursor: "pointer",
                background: active ? COLORS.raised : "transparent",
                border: `1px solid ${active ? `${COLORS.accent}66` : "transparent"}`,
                color: active ? COLORS.text : COLORS.textDim,
              }}
            >
              <span style={{ fontSize: 13, fontWeight: active ? 700 : 500 }}>
                {item.label}
              </span>
              <span
                style={{
                  fontSize: 11,
                  fontFamily: mono,
                  color: active ? metaColor : COLORS.textMuted,
                }}
              >
                {item.meta}
              </span>
            </button>
          );
        })}
      </nav>

      <div className="hydra-settings-content" role="tabpanel">
        <header
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "flex-start",
            gap: 12,
            flexWrap: "wrap",
            paddingBottom: 12,
            borderBottom: `1px solid ${COLORS.panelBorder}`,
          }}
        >
          <div>
            <h2
              style={{
                fontFamily: heading,
                fontSize: 20,
                fontWeight: 700,
                color: COLORS.text,
                margin: "0 0 4px",
              }}
            >
              {sectionMeta.title}
            </h2>
            <p style={{ fontSize: 13, color: COLORS.textDim, margin: 0 }}>
              {sectionMeta.desc}
            </p>
          </div>
          <Pill label={sectionMeta.scope.label} tone={sectionMeta.scope.tone} />
        </header>

        {status && (
          <div
            role="status"
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              gap: 12,
              padding: "10px 14px",
              borderRadius: 6,
              fontSize: 13,
              background:
                status.type === "success"
                  ? `${COLORS.accent}16`
                  : status.type === "error"
                    ? `${COLORS.danger}16`
                    : `${COLORS.blue}16`,
              color:
                status.type === "success"
                  ? COLORS.accent
                  : status.type === "error"
                    ? COLORS.danger
                    : COLORS.blue,
              border: `1px solid ${
                status.type === "success"
                  ? `${COLORS.accent}44`
                  : status.type === "error"
                    ? `${COLORS.danger}44`
                    : `${COLORS.blue}44`
              }`,
            }}
          >
            <span>{status.msg}</span>
            <button
              type="button"
              aria-label="Dismiss notice"
              onClick={() => setStatus(null)}
              style={{
                background: "transparent",
                border: "none",
                color: "inherit",
                cursor: "pointer",
                fontFamily: mono,
                fontSize: 14,
                padding: "0 4px",
              }}
            >
              ×
            </button>
          </div>
        )}

        {section === "trading" && (
          <>
            <Card
              title="Engine mode"
              subtitle="Same switch as the header. Switching asks for confirmation before changing or starting an engine."
              badge={
                <Pill
                  label={(engineMode || "offline").toUpperCase()}
                  tone={
                    engineMode === "live"
                      ? "accent"
                      : engineMode === "paper"
                        ? "warn"
                        : "blue"
                  }
                />
              }
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 12,
                  flexWrap: "wrap",
                }}
              >
                <div>{modeToggle}</div>
                <span style={{ fontSize: 12, fontFamily: mono, color: COLORS.textMuted }}>
                  {switching ? "Switching engine..." : modeSummary}
                </span>
              </div>
            </Card>

            <Card
              title="Trading limits"
              subtitle={
                hasEngine
                  ? "Both controls default to off. Changes apply to the running engine on save."
                  : "Start a live, paper, or demo engine above to view and save trading limits."
              }
              badge={
                !hasEngine ? (
                  <Pill label="No engine running" tone="muted" />
                ) : prefsDirty ? (
                  <Pill label="Unsaved changes" tone="warn" />
                ) : (
                  <Pill label="Synced" tone="accent" />
                )
              }
            >
              <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
                <div className="hydra-settings-row">
                  <div>
                    <div style={{ fontSize: 14, fontWeight: 600, color: COLORS.text }}>
                      Cancel resting orders on exit
                    </div>
                    <div style={{ fontSize: 13, color: COLORS.textDim, marginTop: 3, lineHeight: 1.45 }}>
                      {cancelOnExit
                        ? "On. Stopping Hydra sends cancel-all for open Kraken orders before exit."
                        : "Off. Working limit orders stay open on Kraken after Hydra stops."}
                    </div>
                  </div>
                  <ToggleSwitch
                    checked={cancelOnExit}
                    onChange={setCancelOnExit}
                    label="Cancel resting orders on exit"
                    disabled={!hasEngine}
                  />
                </div>

                <div
                  style={{
                    borderTop: `1px solid ${COLORS.panelBorder}`,
                    paddingTop: 18,
                  }}
                >
                  <div className="hydra-settings-row">
                    <div>
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          flexWrap: "wrap",
                        }}
                      >
                        <span style={{ fontSize: 14, fontWeight: 600, color: COLORS.text }}>
                          Drawdown limit
                        </span>
                        <Pill
                          label={drawdownEnabled ? `${drawdownValue}%` : "Off"}
                          tone={drawdownEnabled ? "warn" : "muted"}
                        />
                      </div>
                      <div style={{ fontSize: 13, color: COLORS.textDim, marginTop: 3, lineHeight: 1.45 }}>
                        {drawdownEnabled
                          ? `At ${drawdownValue}% below peak, Hydra sells the open book and blocks new buys — locking the dip in as a realized loss.`
                          : "Off. Unrealized dips stay open, and Hydra does not sell the book or stop buying because of them."}
                      </div>
                    </div>
                    <ToggleSwitch
                      checked={drawdownEnabled}
                      onChange={setDrawdownEnabled}
                      label="Enable drawdown limit"
                      disabled={!hasEngine}
                    />
                  </div>

                  {drawdownEnabled && (
                    <div
                      style={{
                        marginTop: 14,
                        padding: 14,
                        borderRadius: 6,
                        background: COLORS.raised,
                        border: `1px solid ${COLORS.panelBorder}`,
                        opacity: hasEngine ? 1 : 0.55,
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          gap: 6,
                          flexWrap: "wrap",
                          marginBottom: 12,
                        }}
                      >
                        {DRAWDOWN_PRESETS.map((pct) => {
                          const selected = drawdownValue === pct;
                          return (
                            <button
                              key={pct}
                              type="button"
                              disabled={!hasEngine}
                              onClick={() => setDrawdownValue(pct)}
                              style={{
                                padding: "5px 11px",
                                borderRadius: 4,
                                fontFamily: mono,
                                fontSize: 12,
                                fontWeight: 600,
                                cursor: hasEngine ? "pointer" : "not-allowed",
                                background: selected ? `${COLORS.warn}26` : COLORS.panel,
                                color: selected ? COLORS.warn : COLORS.textDim,
                                border: `1px solid ${selected ? COLORS.warn : COLORS.panelBorder}`,
                              }}
                            >
                              {pct}%
                            </button>
                          );
                        })}
                      </div>
                      <input
                        type="range"
                        min="5"
                        max="50"
                        step="1"
                        disabled={!hasEngine}
                        value={drawdownValue}
                        onChange={(e) => setDrawdownValue(Number(e.target.value))}
                        aria-label="Drawdown limit"
                        className="hydra-range"
                      />
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          fontSize: 11,
                          fontFamily: mono,
                          color: COLORS.textMuted,
                          marginTop: 4,
                        }}
                      >
                        <span>5% (tight)</span>
                        <span>25%</span>
                        <span>50% (wide)</span>
                      </div>
                    </div>
                  )}
                </div>

                <div
                  style={{
                    display: "flex",
                    justifyContent: "flex-end",
                    alignItems: "center",
                    gap: 10,
                    paddingTop: 12,
                    borderTop: `1px solid ${COLORS.panelBorder}`,
                    flexWrap: "wrap",
                  }}
                >
                  {prefsDirty && hasEngine && (
                    <ActionButton onClick={handleResetTrading} tone="neutral">
                      Reset
                    </ActionButton>
                  )}
                  <ActionButton
                    onClick={handleSaveTrading}
                    disabled={!hasEngine || savingPrefs || !prefsDirty}
                    tone="accent"
                  >
                    {savingPrefs ? "Saving..." : "Save trading limits"}
                  </ActionButton>
                </div>
              </div>
            </Card>
          </>
        )}

        {section === "exchanges" && (
          <>
            <Card
              title="Kraken spot key"
              subtitle="Hydra places Kraken spot limit post-only orders only and cannot withdraw. Saved keys override .env on the next start; a key exported directly in the shell still wins."
              badge={<Pill label={krakenBadge.label} tone={krakenBadge.tone} />}
            >
              <CollapsibleGuide
                title="Setup & required Kraken API permissions"
                open={krakenGuideOpen}
                onToggle={() => setKrakenGuideOpen((v) => !v)}
              >
                <ol
                  style={{
                    fontSize: 12,
                    color: COLORS.textDim,
                    margin: 0,
                    paddingLeft: 18,
                    lineHeight: 1.6,
                  }}
                >
                  <li>In Kraken Pro, open Settings → API and create a Spot key (not Futures).</li>
                  <li>
                    Enable Query Funds, Query Open Orders &amp; Trades, Query Closed Orders &amp;
                    Trades, Create &amp; Modify Orders, Cancel/Close Orders, and WebSocket API.
                  </li>
                  <li>
                    Leave Withdraw Funds, Deposit Funds, Add Withdrawal Addresses, Earn, Export
                    Data, and key 2FA off. Leave IP allowlist empty if you use a VPN.
                  </li>
                  <li>Save stores the key encrypted for this account, then restart the agent.</li>
                </ol>
              </CollapsibleGuide>

              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                <div>
                  <label htmlFor="kraken-api-key" style={labelStyle}>
                    Kraken API key
                  </label>
                  <input
                    id="kraken-api-key"
                    type="text"
                    autoComplete="off"
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder="Paste public API key"
                    style={inputStyle}
                  />
                </div>
                <div>
                  <label htmlFor="kraken-api-secret" style={labelStyle}>
                    Kraken API secret
                  </label>
                  <div style={{ display: "flex", gap: 8 }}>
                    <input
                      id="kraken-api-secret"
                      type={showKrakenSecret ? "text" : "password"}
                      autoComplete="off"
                      value={apiSecret}
                      onChange={(e) => setApiSecret(e.target.value)}
                      placeholder="Paste private key"
                      style={{ ...inputStyle, flex: 1 }}
                    />
                    <ActionButton
                      tone="neutral"
                      onClick={() => setShowKrakenSecret((v) => !v)}
                      style={{ minWidth: 68, padding: "0 12px" }}
                    >
                      {showKrakenSecret ? "Hide" : "Show"}
                    </ActionButton>
                  </div>
                </div>
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 12,
                    marginTop: 4,
                    flexWrap: "wrap",
                  }}
                >
                  <span style={{ fontSize: 12, color: COLORS.textMuted }}>
                    Whitespace is trimmed on save. Never written to .env.
                  </span>
                  <ActionButton
                    onClick={() => handleSaveExchange("kraken")}
                    disabled={savingKraken || !apiKey.trim() || !apiSecret.trim()}
                    tone="accent"
                  >
                    {savingKraken ? "Saving..." : "Save Kraken key"}
                  </ActionButton>
                </div>
              </div>
            </Card>

            <Card
              title="Coinbase view key"
              subtitle="Optional read-only Coinbase Advanced Trade key for portfolio view. Hydra does not place Coinbase orders."
              badge={<Pill label="Read-only · no orders" tone="muted" />}
            >
              <CollapsibleGuide
                title="Coinbase Advanced Trade setup steps"
                open={coinbaseGuideOpen}
                onToggle={() => setCoinbaseGuideOpen((v) => !v)}
              >
                <ol
                  style={{
                    fontSize: 12,
                    color: COLORS.textDim,
                    margin: 0,
                    paddingLeft: 18,
                    lineHeight: 1.6,
                  }}
                >
                  <li>In Coinbase Developer Platform, create a secret API key with View only.</li>
                  <li>Leave Trade and Transfer disabled. There is no passphrase on this key.</li>
                  <li>Paste the JSON name field and the BEGIN EC PRIVATE KEY block below.</li>
                </ol>
              </CollapsibleGuide>

              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                <div>
                  <label htmlFor="coinbase-key-name" style={labelStyle}>
                    Coinbase key name
                  </label>
                  <input
                    id="coinbase-key-name"
                    type="text"
                    autoComplete="off"
                    value={cbKey}
                    onChange={(e) => setCbKey(e.target.value)}
                    placeholder="organizations/…/apiKeys/…"
                    style={inputStyle}
                  />
                </div>
                <div>
                  <label htmlFor="coinbase-private-key" style={labelStyle}>
                    Coinbase private key
                  </label>
                  <textarea
                    id="coinbase-private-key"
                    rows={3}
                    value={cbSecret}
                    onChange={(e) => setCbSecret(e.target.value)}
                    placeholder="-----BEGIN EC PRIVATE KEY-----"
                    style={{ ...inputStyle, fontFamily: mono, fontSize: 12 }}
                  />
                </div>
                <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 4 }}>
                  <ActionButton
                    onClick={() => handleSaveExchange("coinbase")}
                    disabled={savingCoinbase || !cbKey.trim() || !cbSecret.trim()}
                    tone="accent"
                  >
                    {savingCoinbase ? "Saving..." : "Save Coinbase key"}
                  </ActionButton>
                </div>
              </div>
            </Card>
          </>
        )}

        {section === "ai" && (
          <>
            <Card
              title="AI providers"
              subtitle="Trading does not require AI — deterministic guardrails (R1–R11) run either way. A provider key powers the brain (veto or exit only, never open) and companions."
              badge={
                aiBrain?.provider ? (
                  <Pill label={`Brain: ${aiBrain.provider}`} tone="blue" />
                ) : connectedAi.length ? (
                  <Pill label="Companions ready" tone="risk" />
                ) : (
                  <Pill label="Off" tone="muted" />
                )
              }
            >
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {[
                  ["anthropic", "Anthropic", "sk-ant-..."],
                  ["xai", "xAI", "xai-..."],
                ].map(([id, label, ph]) => {
                  const isConnected = connectedAi.includes(id);
                  const busy = !!savingAi[id];
                  const val = aiKeys[id] || "";
                  return (
                    <div key={id} className="hydra-settings-provider-row">
                      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                        <label
                          htmlFor={`ai-${id}`}
                          style={{ fontSize: 13, fontWeight: 600, color: COLORS.text }}
                        >
                          {label}
                        </label>
                        <div>
                          <Pill
                            label={isConnected ? "Connected" : "Not set"}
                            tone={isConnected ? "accent" : "muted"}
                          />
                        </div>
                      </div>
                      <input
                        id={`ai-${id}`}
                        type="password"
                        autoComplete="off"
                        value={val}
                        onChange={(e) => setAiKeys((k) => ({ ...k, [id]: e.target.value }))}
                        placeholder={isConnected ? "Replace saved key..." : ph}
                        style={inputStyle}
                      />
                      <ActionButton
                        onClick={() => handleSaveAiKey(id)}
                        disabled={busy || !val.trim()}
                        tone="risk"
                      >
                        {busy ? "Saving..." : "Save"}
                      </ActionButton>
                    </div>
                  );
                })}
              </div>
            </Card>

            <Card
              title="External agent (MCP)"
              subtitle="Connect Claude Code or Claude Desktop on your own plan with no API key stored here. Its tools are strictly read-only."
              badge={<Pill label="Read-only" tone="blue" />}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 10,
                  padding: "10px 12px",
                  borderRadius: 6,
                  background: COLORS.raised,
                  border: `1px solid ${COLORS.panelBorder}`,
                  flexWrap: "wrap",
                }}
              >
                <code style={{ fontFamily: mono, fontSize: 12, color: COLORS.text }}>
                  {MCP_COMMAND}
                </code>
                <ActionButton
                  tone={copiedMcp ? "accent" : "neutral"}
                  onClick={handleCopyMcp}
                  style={{ minHeight: 32, padding: "5px 12px", fontSize: 12 }}
                >
                  {copiedMcp ? "Copied" : "Copy"}
                </ActionButton>
              </div>
            </Card>
          </>
        )}

        {section === "account" && (
          <>
            <Card
              title="Change password"
              subtitle="Updates your local dashboard account on this machine. Does not require a working Kraken key."
              badge={
                <Pill
                  label={username ? `${username} · ${roleLabel.toUpperCase()}` : roleLabel.toUpperCase()}
                  tone={isAdmin ? "accent" : "muted"}
                />
              }
            >
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                <div>
                  <label htmlFor="settings-cur-pw" style={labelStyle}>
                    Current password
                  </label>
                  <input
                    id="settings-cur-pw"
                    type="password"
                    autoComplete="current-password"
                    value={currentPassword}
                    onChange={(e) => setCurrentPassword(e.target.value)}
                    placeholder="Current password"
                    style={inputStyle}
                  />
                </div>
                <div>
                  <label htmlFor="settings-new-pw" style={labelStyle}>
                    New password
                  </label>
                  <input
                    id="settings-new-pw"
                    type="password"
                    autoComplete="new-password"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    placeholder="8 or more characters"
                    style={inputStyle}
                  />
                </div>
                <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 4 }}>
                  <ActionButton
                    onClick={handleChangePassword}
                    disabled={changingPassword || !currentPassword || !newPassword}
                    tone="neutral"
                  >
                    {changingPassword ? "Saving..." : "Save new password"}
                  </ActionButton>
                </div>
              </div>
            </Card>

            {isAdmin && (
              <Card
                title="Add an account"
                subtitle="Creates a standard user account on this machine (not an admin). They manage their own keys and password after sign-in."
                badge={<Pill label="Admin only" tone="blue" />}
              >
                <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                  <div>
                    <label htmlFor="settings-new-user" style={labelStyle}>
                      Username
                    </label>
                    <input
                      id="settings-new-user"
                      type="text"
                      autoComplete="off"
                      value={newUsername}
                      onChange={(e) => setNewUsername(e.target.value)}
                      placeholder="Username"
                      style={inputStyle}
                    />
                  </div>
                  <div>
                    <label htmlFor="settings-new-user-pw" style={labelStyle}>
                      Password
                    </label>
                    <input
                      id="settings-new-user-pw"
                      type="password"
                      autoComplete="new-password"
                      value={newUserPassword}
                      onChange={(e) => setNewUserPassword(e.target.value)}
                      placeholder="8 or more characters"
                      style={inputStyle}
                    />
                  </div>
                  <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 4 }}>
                    <ActionButton
                      onClick={handleAddUser}
                      disabled={addingUser || !newUsername.trim() || !newUserPassword}
                      tone="neutral"
                    >
                      {addingUser ? "Creating..." : "Add account"}
                    </ActionButton>
                  </div>
                </div>
              </Card>
            )}
          </>
        )}
      </div>
    </div>
  );
}
