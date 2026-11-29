# HYDRA

[![CI](https://github.com/eternal-roman/hydra/actions/workflows/ci.yml/badge.svg)](https://github.com/eternal-roman/hydra/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)

**Regime-adaptive Kraken spot trading agent.** It detects trending, ranging and volatile markets, switches among Momentum, Mean Reversion, Grid and Defensive strategies, and places **limit post-only** orders only. A live React dashboard is included.

> **Not financial advice.** Experimental research software; crypto trading can lose money, and neither backtests nor rails are guarantees. The live engine path is **capital-preservation rails** (hold-through, daily trend overlay, friction; a drawdown limit only if you set one in Settings), not a proven growth-alpha claim. Research surfaces (the S3 shadow book, heartbeat P(up)) display and shadow only; they never place orders.

## Highlights

- **Evidence-gated daily trend sleeve**, the strategy with the best evidence here. A pair trades it only after a pre-registered gate passes on **your own** history; see [What Hydra trades](#what-hydra-trades-and-how-to-prove-it).
- **Regime switching** on pure-Python indicators (Wilder RSI/ATR, Bollinger, MACD, EMAs).
- **Pairs:** `BTC/USD` and `ETH/USD` by default, each independent. `--pairs auto` seeds those cores in your funded stable quote and adds a satellite per other held Kraken asset. ZEC is not included, even when held. Explicit SOL pairs restore the legacy triangle, with the bridge signal-only. An explicit `ZEC/USD` still trades that pair.
- **Hold-through rails** (default on, `HYDRA_HOLD_THROUGH=0` off): TREND_UP entries at ≥0.65 confidence, flatten downs, ride mid-trends. Defense and capture discipline, not a profit claim.
- **Daily trend-ensemble overlay** (default on, except SOL, which stays off; `HYDRA_TREND_OVERLAY=0` off): SMA200, EMA20×100 and Donchian 55 on daily closes gate entries, flatten on a regime flip and size by volatility target. Gated on real tape (`.hydra-flywheel/trend_overlay_gate.json`).
- **AI quant pipeline** (optional): Market Quant, Risk Manager, Grok, and the deterministic R1–R11 rules.
- **Research stack:** backtests, walk-forward, a paper flywheel (never live orders), the S3 bounce surface (shadow with `HYDRA_S3_STRATEGY=1`) and the heartbeat P(up) sparkline (`HYDRA_HEARTBEAT_SURFACE=0` off). None of them places orders.
- **Companions:** chat and proposals; live execution is opt-in.

## Safety (non-negotiable)

| Rule | Detail |
|------|--------|
| Spot only | No futures, margin or options orders |
| Limit post-only | `--type limit --oflags post`, never market |
| Rate limit | ≥ 2s between Kraken REST calls |
| Drawdown limit | Off until you set one in Settings. A set limit sells that book and blocks new buys |
| Companion live | `HYDRA_COMPANION_LIVE_EXECUTION` default **off** |
| Hold-through | `HYDRA_HOLD_THROUGH` default **on** |

Binding text, including the failure behind each rule: [`CLAUDE.md`](CLAUDE.md).

## Quick start

```bash
git clone https://github.com/eternal-roman/hydra.git && cd hydra
bash install.sh                         # Windows: powershell -ExecutionPolicy Bypass -File install.ps1
source .venv/bin/activate               # Windows: .venv\Scripts\Activate.ps1
hydra doctor                            # read-only check; --for paper or --for live

# Start here: dashboard + offline demo agent. No keys, no WSL, no kraken-cli,
# no orders, nothing saved. Open http://localhost:3000 and sign in.
bash start_demo.sh                      # Windows: start_demo.bat

# Offline, no keys, no WSL: synthetic candles, paper fills, WS :8765
python hydra_agent.py --demo --duration 30 --balance 1000
python hydra_engine.py              # engine synthetic walk (stdlib only)
python hydra_backtest.py            # backtest on a synthetic series
python hydra_flywheel.py --report   # paper flywheel report
```

The installer creates `.venv`, installs Hydra editable with the heartbeat package and the dashboard's npm packages, and runs `hydra doctor`. It never downloads kraken-cli; it says how to get it. The manual route still works: `pip install -r requirements.txt` and `cd dashboard && npm install`.

The installer also installs **Hydra Trader** for this checkout and replaces any older Hydra shortcut that still points somewhere else. Windows writes a desktop shortcut and a Start Menu shortcut, using `dashboard/public/favicon.ico`. Linux writes a Freedesktop entry on the desktop (when that folder exists) and in `~/.local/share/applications`, using `favicon.png`, and opens a terminal because the launcher is a console program. macOS writes `~/Applications/Hydra Trader.app` and the same app on the desktop; a double-click opens Terminal. Every launcher prefers `.venv` when it is present. `hydra shortcuts` checks this; `hydra shortcuts --apply` writes it again. A machine with no Desktop folder still gets the menu entry. The desktop program starts the live agent after the cancel window.

`--demo` never calls kraken-cli or loads API keys. Paper and live check for kraken-cli at start and exit with the fix when it is missing.

**Paper and live** need [kraken-cli](https://github.com/krakenfx/kraken-cli) 0.4.1+. Windows calls it through WSL Ubuntu. Linux and macOS call `kraken` on PATH. Paper uses public OHLC and `kraken paper`, no keys. Live also needs Kraken API keys with spot trade and **no withdraw**. A Coinbase Advanced Trade view key can be saved on the same machine; Hydra does not place Coinbase orders. The dashboard needs Node.js 18+.

A new install keeps `hydra_users.db` and `hydra_auth_state.json` outside the repo: Windows `%APPDATA%\Hydra`, Linux and macOS `$XDG_CONFIG_HOME/hydra` or `~/.config/hydra`. A file that is already in the repo stays there. The first sign-in sets the local username and password. Kraken and Coinbase keys saved from Settings are encrypted in that database and loaded into the process on start. They are not written to a file.

```bash
cp .env.example .env                    # keys for live only; never commit .env

python hydra_agent.py --mode competition --paper              # paper
python hydra_agent.py --balance 100                           # live: BTC/USD, ETH/USD
python hydra_agent.py --pairs SOL/USD,SOL/BTC,BTC/USD         # live: legacy SOL triangle
cd dashboard && npm run dev             # http://localhost:3000 → ws://127.0.0.1:8765

start_all.bat                           # Windows: dashboard + the LIVE production agent (10 s to cancel)
start_hydra.bat                         # Windows production: --pairs auto --mode competition --resume
bash start_all.sh                       # Linux and macOS: dashboard + the LIVE production agent
bash start_hydra.sh                     # Linux and macOS production, same flags
```

### What Hydra trades, and how to prove it

Each pair runs one of two strategies, decided by evidence at start-up:

| Strategy | When | What it does |
|---|---|---|
| Daily trend sleeve | Its pre-registered gate PASSED, significantly, on your data for that asset. SOL never qualifies | Long-or-flat on the daily trend ensemble (SMA200, EMA20/100, Donchian 55/20) on completed closes, vol-targeted, re-sized every 30 days; no LLM or rule vetoes |
| 1h rails engine | Otherwise (the default with no gate result) | Capital preservation; in practice it almost never trades |

```bash
run_strategy_gate.bat                             # Windows: refresh history, run the gate, show the result
# or step by step:
python -m tools.refresh_history                   # update hydra_history.sqlite
python tools/trend_sleeve_gate.py --engine        # the pre-registered test (minutes)
python -m hydra_strategy_gate                     # what Hydra will trade, per pair
```

Restart the agent to apply; `HYDRA_TREND_SLEEVE=1` / `0` overrides the evidence. SOL stays on the 1h engine either way. Re-run the gate quarterly: results older than 180 days switch `auto` back off. The gate needs 5+ years of daily history per asset. Build the store once from Kraken's trade-history archive (`python -m tools.bootstrap_history --zip <archive.zip>`), or every pair reports `INSUFFICIENT_DATA` and stays on the 1h engine. Every pair card shows its trade plan: the daily close that flips it and where the breaker sits. The rules and the evidence behind each are in [`docs/TRADE_PLAN.md`](docs/TRADE_PLAN.md). It is not a money machine: the sleeve earns when crypto trends up and holds cash otherwise.

### Config

| Source | Purpose |
|--------|---------|
| `.env` / `.env.example` | API keys and `HYDRA_*` kill switches ([`docs/REFERENCE.md`](docs/REFERENCE.md#env-flags-kill-switches-and-opt-ins)) |
| `--pairs` / `--quote` / `HYDRA_QUOTE` | Pairs. `--quote` only changes the `--pairs auto` fallback quote |
| `--demo` / `--paper` / `--resume` / `--mode` | Offline demo, paper, snapshot resume, Kelly mode |
| `python hydra_auth.py create-user` / `reset-password` | Dashboard login (create never overwrites) |

## Architecture

```
Candle/Ticker WS → per pair, one of:
   trend sleeve (gate PASS): completed daily closes → ensemble → long/flat → vol-target size
   1h rails engine:          indicators → regime → strategy signal
        → hold-through + daily trend overlay (default on)
        → friction (entries) → drawdown limit, only if Settings set one
        → (optional) AI brain + R1–R11 / QFE
        → Kelly size → limit post-only (kraken-cli / WSL)
        → ExecutionStream / journal / snapshot → dashboard WS :8765
        ↳ parallel: S3 QI ± shadow | heartbeat P(up) surface  (never orders)
```

Backtests replay `HydraEngine` (and the coordinator); the AI brain is not on the backtest path. File-by-file roles: [`docs/REFERENCE.md`](docs/REFERENCE.md#modules).

## Testing

CI runs on every PR to `main`: Python 3.11 and 3.12, the dashboard build, and the smoke and mock harness.

```bash
python -m pytest tests/ -q
python tests/live_harness/harness.py --mode mock    # mandatory for placement changes
cd dashboard && npm run build
```

Harness modes are `smoke`, `mock`, `validate` and `live` (explicit flag); see [`tests/live_harness/README.md`](tests/live_harness/README.md).

## Security

- Report vulnerabilities privately via [Security Advisories](https://github.com/eternal-roman/hydra/security/advisories/new); see [`SECURITY.md`](SECURITY.md).
- Secrets stay local and gitignored: `.env`, `hydra_*_token.json`, `hydra_auth_state.json`, `*.db`.
- The dashboard WS binds loopback and authenticates **both directions**: a socket gets no account state until it presents the per-process token (or a JWT in production mode).
- Kraken credentials stay in the environment. On Windows they reach WSL through `WSLENV`, never through `wsl` argv. Linux and macOS pass `kraken` on PATH with the same rule.

## Docs

One map: [`docs/INDEX.md`](docs/INDEX.md). Agent rules are [`CLAUDE.md`](CLAUDE.md). Formulas and risk rules are [`SKILL.md`](SKILL.md).

## Troubleshooting

| Issue | Fix |
|-------|-----|
| A pair never trades | It is on the 1h rails engine; the `[STRATEGY]` boot line and the pair card say why. Run `run_strategy_gate.bat` |
| No trades on the rails engine | Hold-through blocks non-TREND_UP BUYs; min confidence is 0.65; friction may skip thin entries. `HYDRA_HOLD_THROUGH=0` gives the raw engine |
| `kraken: command not found` | Windows: install kraken-cli in WSL and `source ~/.cargo/env`. Linux and macOS: install it on PATH. Or use `--demo` |
| Wrong WSL distro | `wsl -l -v`, then set `HYDRA_WSL_DISTRO` |
| Paper mode idle, 0 ticks | Needs working kraken-cli OHLC; use `--demo` without WSL |
| Port 3000 taken | Vite uses `strictPort`: free the port |
| Port 8765 taken | The production watchdog waits and prints the PID holding it, then starts once it is free. Stop that process, or pass `--ws-port` |
| Dashboard disconnected | The agent hosts `ws://127.0.0.1:8765` (not `localhost`/IPv6) |
| Dashboard connects, then shows nothing | WS auth failed: the UI must be served from the checkout whose agent wrote `hydra_ws_token_<port>.json` for the port it follows. The LIVE / PAPER / DEMO switch returns to the main engine on :8765. Unauthenticated sockets get no state and close after `HYDRA_WS_AUTH_GRACE_S` (default 10s) |
| Kraken Account is empty in live or paper | The panel reads the exchange. A rejected key or a Kraken lockout is written on the card, and Hydra reads the account again after the lockout. Demo has no exchange account. The large balance stays on engine books until that read succeeds |
| Forgot dashboard password | `python hydra_auth.py reset-password <user>` |

## License

[MIT](LICENSE) © 2026 eternal-roman
