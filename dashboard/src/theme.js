// dashboard/src/theme.js
//
// Hydra design tokens: the ONE place colours are defined (M14, v2.38
// track). App.jsx and every component import from here, and an ESLint rule
// rejects hex literals anywhere else. `applyCssVariables()` also writes them
// to :root as --hydra-* for the stylesheet.
//
// Palette (contrast measured against `panel`): darker surfaces, brighter
// signal colours, and every text colour at WCAG AA (4.5:1) or better. HOLD
// is neutral slate, not amber: it is the resting state on almost every tick,
// and amber also means "warning".

const TOKENS = {
  bg: "#030304", // page
  panel: "#0b0b0e", // cards
  raised: "#131318", // inputs, nested blocks, hover
  border: "#23232b", // card and divider lines (1.26:1)
  text: "#f7f7f8", // primary text, values (18.4:1)
  textDim: "#b4b4bf", // labels (9.6:1)
  textMuted: "#8a8a96", // captions (5.8:1; was #71717a, 3.67:1)
  up: "#1ee59b", // TREND_UP, BUY, profit, connected (11.9:1)
  down: "#ff4d5e", // TREND_DOWN, SELL, loss, error (6.1:1)
  caution: "#ffb21f", // RANGING, warnings (10.9:1)
  hold: "#94a3b8", // HOLD, flat, idle (7.7:1)
  volatile: "#a77bff", // VOLATILE, grid (6.5:1; was #8b5cf6, 4.18:1)
  info: "#4c9bff", // links, neutral highlights, FX session (7.0:1)
  risk: "#c9b2ff", // risk and AI annotations (10.6:1)
  brand: "#1ee59b", // logo and active tab; separate from BUY so it can move
  brandDeep: "#0d9488", // second stop of the logo gradient
  onVivid: "#0b0b0b", // dark text on vivid fills (6.3:1 to 12.4:1)
  white: "#ffffff",
  demo: "#7dd3fc", // DEMO badge
  paper: "#fbbf24", // PAPER badge
};

// Semantic names the code uses. The legacy names (accent, danger, warn,
// blue, purple, panelBorder, buy/sell, trend*, ranging) alias the tokens so
// existing components keep working.
export const COLORS = {
  ...TOKENS,
  panelBorder: TOKENS.border,
  accent: TOKENS.brand,
  danger: TOKENS.down,
  warn: TOKENS.caution,
  blue: TOKENS.info,
  purple: TOKENS.volatile,
  buy: TOKENS.up,
  sell: TOKENS.down,
  trendUp: TOKENS.up,
  trendDown: TOKENS.down,
  ranging: TOKENS.caution,
};

export const mono = "'JetBrains Mono', monospace";
export const heading = "'Space Grotesk', 'JetBrains Mono', monospace";

export const regimeColor = (r) =>
  ({
    TREND_UP: COLORS.trendUp,
    TREND_DOWN: COLORS.trendDown,
    RANGING: COLORS.ranging,
    VOLATILE: COLORS.volatile,
  })[r] || COLORS.textDim;

export const signalColor = (s) =>
  ({ BUY: COLORS.buy, SELL: COLORS.sell, HOLD: COLORS.hold })[s] || COLORS.textDim;

// Wilcoxon verdict colours (LabPane). better=accent (green),
// worse=danger (red), null=muted.
export const wilcoxonColor = (v) => {
  const k = String(v || "").toLowerCase();
  if (k === "better") return COLORS.accent;
  if (k === "worse") return COLORS.danger;
  return COLORS.textMuted;
};

/** Write every token to :root as --hydra-<name> (index.css reads them). */
export function applyCssVariables(root = typeof document !== "undefined" ? document.documentElement : null) {
  if (!root || !root.style) return;
  for (const [name, value] of Object.entries(COLORS)) {
    root.style.setProperty(`--hydra-${name.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}`, value);
  }
}
