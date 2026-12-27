# HYDRA

[![CI](https://github.com/eternal-roman/hydra/actions/workflows/ci.yml/badge.svg)](https://github.com/eternal-roman/hydra/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)

**A Kraken spot trading agent that follows the daily trend.** It holds BTC and ETH while their trend is up, holds cash while it is not, sizes by volatility, and places **limit post-only** orders only. A live React dashboard is included.

> **Not financial advice.** Crypto trading can lose money, and a backtest is not a promise. On seven coins the rule was not designed on, it returned 9.0% a year after fees with a worst drop of 13.1% (2018–2026, 40% position cap). Holding the same coins at the same size returned 11.7% with a worst drop of 22.5%. T-bills paid about 2.7% a year. 2025 and 2026 were slightly negative. Methods, limits and everything that failed: [`research/EVIDENCE.md`](research/EVIDENCE.md).

## What it does

- **Decides once a day per pair**, on completed daily closes. The dashboard's Trade plan panel shows the price that flips the next decision.
- **Sizes by risk.** A position cap (40% in competition mode, which the launchers use, 30% otherwise; 10–95% in Settings) shrinks when volatility is high, and the position is re-sized every 30 days.
- **Trades BTC/USD and ETH/USD** by default. `--pairs auto` uses your funded stable quote; other coins you hold are traded only if you set `HYDRA_AUTO_SATELLITES=1`.
- **Learns from failures.** `python -m tools.strategy_lab` judges a new idea on unseen coins, records the verdict and refuses to retry a failed one. `strategy_lab review` compares what your fills cost with what the backtests assume.
- **Optional:** AI companions that explain and propose trades (paper unless you opt in), a read-only MCP server, backtests in the RESEARCH tab.

## Safety (non-negotiable)

| Rule | Detail |
|------|--------|
| Spot only | No futures, margin or options orders |
| Limit post-only | `--type limit --oflags post`, never market |
| Rate limit | ≥ 2s between Kraken REST calls |
| Risk | Set by the position cap and volatility. There is no drawdown kill switch |
| Your orders | Exit leaves resting orders alone; Hydra cancels only its own |
| Companion live | `HYDRA_COMPANION_LIVE_EXECUTION` default **off** |

Full rules: [`CLAUDE.md`](CLAUDE.md).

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
```

The installer creates `.venv`, installs Hydra and the dashboard's npm packages, adds a **Hydra Trader** desktop shortcut that starts the live agent after a cancel window, and runs `hydra doctor`. It does not download kraken-cli. `hydra shortcuts --apply` writes the shortcut again.

`--demo` never calls kraken-cli or loads API keys. Paper and live check for kraken-cli at start and exit with the fix when it is missing.

**Paper and live** need [kraken-cli](https://github.com/krakenfx/kraken-cli) 0.4.1+. Windows calls it through WSL Ubuntu. Linux and macOS call `kraken` on PATH. Paper uses public OHLC and `kraken paper`, no keys. Live also needs Kraken API keys with spot trade and **no withdraw**. A Coinbase Advanced Trade view key can be saved on the same machine; Hydra does not place Coinbase orders. The dashboard needs Node.js 20.19+.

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

### Config

| Source | Purpose |
|--------|---------|
| `.env` / `.env.example` | API keys and `HYDRA_*` kill switches ([`docs/REFERENCE.md`](docs/REFERENCE.md#env-flags-kill-switches-and-opt-ins)) |
| `--pairs` / `--quote` / `HYDRA_QUOTE` | Pairs. `--quote` only changes the `--pairs auto` fallback quote |
| `--demo` / `--paper` / `--resume` / `--mode` | Offline demo, paper, snapshot resume, position cap preset (30% or 40%) |
| `python hydra_auth.py create-user` / `reset-password` | Dashboard login (create never overwrites) |

## Architecture

```
Kraken WS → per pair, one HydraEngine:
   completed daily closes → trend score → enter / hold / re-size / exit
        → size: equity × cap × volatility scale
        → limit post-only (kraken-cli) → fills, journal, snapshot → dashboard :8765
   HYDRA_TREND_OVERLAY=0: hourly signals → R1–R11 and optional AI instead (no measured edge)
```

File-by-file roles: [`docs/REFERENCE.md`](docs/REFERENCE.md#modules).

## Testing

CI runs on every PR to `main`: Python 3.11 and 3.12, the dashboard build, and the smoke and mock harness.

```bash
python -m pytest tests -q -n 4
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

[`docs/INDEX.md`](docs/INDEX.md) lists them all.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| A pair never trades | Look at its Trade plan. In cash means the daily trend is down; it lists the close that would buy. A pair needs 210 daily closes, and a book large enough for the exchange minimum |
| `kraken: command not found` | Windows: install kraken-cli in WSL and `source ~/.cargo/env`. Linux and macOS: install it on PATH. Or use `--demo` |
| Wrong WSL distro | `wsl -l -v`, then set `HYDRA_WSL_DISTRO` |
| Paper mode idle, 0 ticks | Needs working kraken-cli OHLC; use `--demo` without WSL |
| Port 3000 taken | Vite uses `strictPort`: free the port |
| Port 8765 taken | The production watchdog waits and prints the PID holding it, then starts once it is free. Stop that process, or pass `--ws-port` |
| Dashboard disconnected | The agent hosts `ws://127.0.0.1:8765` (not `localhost`/IPv6) |
| Dashboard connects, then shows nothing | WS auth failed: the UI must be served from the checkout whose agent wrote `hydra_ws_token_<port>.json` for the port it follows. The LIVE / PAPER / DEMO switch returns to the main engine on :8765. Unauthenticated sockets get no state and close after `HYDRA_WS_AUTH_GRACE_S` (default 10s) |
| Kraken Account is empty in live or paper | The panel reads the exchange. A rejected key or a Kraken lockout is written on the card, and Hydra reads the account again after the lockout. Demo has no exchange account. The large balance stays on engine books until that read succeeds |
| First launch on this computer | The sign-in screen can continue as the local default until you choose a username and password. That default stops working once the account is saved |
| Forgot dashboard password | On the sign-in screen, Reset password on this machine. Or `python hydra_auth.py reset-password <user>` on this computer |
| Add a dashboard user | Create new user on the sign-in screen. The new account is not an admin. Previous profiles are listed there; the password is filled by the browser, not by Hydra |

## License

[MIT](LICENSE) © 2026 eternal-roman
