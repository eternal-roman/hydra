# Reference tables

Modules, env flags and state files, kept out of CLAUDE.md so they load on demand. Update the matching table in the same change as a module add/remove/rename/split, a new env flag or kill switch, or a state-file ownership change. CLAUDE.md repeats the money- and security-critical defaults; keep the two in sync.

## Modules

| id | file | role |
|---|---|---|
| engine | `hydra_engine.py` | indicators, the daily trend (decision, size, plan), the hourly engine, position sizing, fills |
| agent | `hydra_agent.py` | live agent: Kraken CLI via WSL, WS broadcast, execution, reconciler, snapshot + `--resume` |
| brain | `hydra_brain.py` | 3-agent AI: Market Quant + Risk Manager + Grok Strategist |
| derivatives_stream | `hydra_derivatives_stream.py` | Kraken Futures public data via kraken CLI (funding, OI, basis) — read-only, SIGNAL INPUT ONLY |
| quant_rules | `hydra_quant_rules.py` | R1-R11 deterministic guardrails (funding extreme, OI regime, basis euphoric, CVD divergence, contrarian edge, staleness, QFE profit exit) |
| rm_features | `hydra_rm_features.py` | pure engine-internal RM signals (realized vol, DD velocity, fill rate, slippage, cross-pair corr, idle minutes) — stdlib only, no I/O, no mutation |
| tuner | `hydra_tuner.py` | defaults, hard bounds and saved file of the hourly engine's settings. Nothing learns |
| companions | `hydra_companions/` | chat/proposals/nudges/ladder/live executor/souls; per-companion memory is local JSONL (`.hydra-companions/memory/`) |
| backtest | `hydra_backtest.py` | replay engine; reuses HydraEngine verbatim; `HYDRA_VERSION` lives here |
| backtest_metrics | `hydra_backtest_metrics.py` | bootstrap CI, walk-forward, Monte Carlo, regime P&L, sensitivity |
| backtest_server | `hydra_backtest_server.py` | `BacktestWorkerPool` (max=2 daemon, queue=20) + WS via `mount_backtest_routes` |
| backtest_tool | `hydra_backtest_tool.py` | 8 Anthropic tool schemas + dispatcher + `QuotaTracker` (10/d caller, 3 concurrent, 50/d global) |
| experiments | `hydra_experiments.py` | `Experiment` + `ExperimentStore` (RLock); 8 presets; sweep/compare |
| journal_maintenance | `journal_maintenance.py` | journal audit + lockstep purge (agent must be stopped) |
| dashboard | `dashboard/src/App.jsx` | React LIVE/RESEARCH/SETTINGS; RESEARCH and SETTINGS (`SettingsTab.jsx`) split under `components/` |
| pair_registry | `hydra_pair_registry.py` | single source of truth for pair metadata; `Pair` value object + `PairRegistry` (alias resolution, kraken-pairs bootstrap); `STABLE_QUOTES`, `normalize_asset` |
| config | `hydra_config.py` | `TradingTriangle` role-binding + `HydraConfig.from_quote`; `--quote` / `HYDRA_QUOTE` select the `--pairs auto` fallback quote (`DEFAULT_QUOTE = USD`) |
| platform | `hydra_platform.py` | host (`windows`/`linux`/`darwin`), launcher name, the per-user runtime dir for `.env` / auth files, and the advisory agent state-dir lock (`agent_lock_*`, `pid_alive`). Stdlib only. No secret values |
| streams | `hydra_streams.py` | `BaseStream` + Candle/Ticker/Book/Balance/Execution WS streams (kraken CLI subprocesses) |
| kraken_cli | `hydra_kraken_cli.py` | `KrakenCLI` wrapper: WSL on Windows, `kraken` on PATH on Linux and macOS (pin + flag notes in docstring; `forward_credentials`); `KRAKEN_CLI_PINNED` and `preflight` (paper/live exit at boot when `kraken --version` fails; another version only warns) |
| coinbase_key | `hydra_coinbase_key.py` | Coinbase view-key name and PEM check. No auth import, no network, no file write |
| ws_server | `hydra_ws_server.py` | dashboard WS: `DashboardBroadcaster`, auth handshake, per-port `hydra_ws_token_<port>.json`; JWT when `HYDRA_PRODUCTION=1`; Settings launcher (`start_agent`: paper default, live admin-only after the operator confirms — the switch sends `LIVE` only then; the mode this process already runs returns `already_attached` and does not spawn; any other held state directory is refused; local `setup_status` includes `engine_mode` for the login toggle; `default_login`, `local_profiles`, `create_local_user`, `reset_password`, and `resume_session` are local-peer only and never return a password), login throttle, and engine view scoping (`_view_denied`: a browser sees state only as an admin or the engine's `owner`) |
| cli | `hydra_cli.py` | `hydra` command (`pip install -e .` → `hydra`; or `python hydra_cli.py`): `doctor` (read-only setup check, exits 1 on what the mode needs; also checks that Hydra Trader points at this install), `run --profile <account>/<mode>` (opt-in per-account state under `HYDRA_HOME`; live asks for `LIVE`, refuses a held profile and an empty live profile beside repo-root live state), `setup` (idempotent: npm packages, HYDRA_HOME, kraken-cli hint, doctor; the installers call it), `shortcuts [--apply]` (Hydra Trader must point at this checkout: Windows desktop and Start Menu `.lnk` with `favicon.ico`, Linux Freedesktop desktop and applications entries with `favicon.png`, macOS `Hydra Trader.app` in `~/Applications` and on the desktop; `--apply` removes old Hydra shortcuts and writes these; does not delete a source tree), and `migrate --account <name> [--apply]` (dry run by default; refuses while an agent runs; back up, copy, verify, delete, leave a marker). Stdlib only |
| mcp | `hydra_mcp.py` | stdio MCP server for an external agent (Claude Code / Desktop on the operator's own plan): five read-only tools (`hydra_status`, `hydra_pair`, `hydra_journal`, `hydra_trade_plan`, `hydra_dataset_coverage`) that read the running agent over its WS with the per-process token. **No order, engine-control or settings path** (grep-guarded in `tests/test_mcp.py`). `--print-config` prints client snippets. Stdlib + `websockets` |
| auth | `hydra_auth.py` | users DB + JWT/session; saved exchange and AI provider keys (`AI_PROVIDER_ENV`, `apply_ai_keys_to_environ`: encrypted, loaded at start). A name already in the process environment before `.env` is read wins; the saved profile then wins over `.env`. Settings does not write the key into `.env`. An engine started from Settings does not inherit the parent process key; it loads the saved profile itself. Secrets persist in `hydra_auth_state.json` (env overrides); both open on first use, never at import; usernames unique case-insensitively; one credential rule (`username_ok`, `password_problem`) |
| strategy_lab | `tools/strategy_lab.py` | judges a trading idea on unseen coins, delisted ones included, and records it in `research/ledger.json`; `evidence` prints the tables in `research/EVIDENCE.md`; `review` compares live fills, measured from the daily close decided on, with the assumed 50 bps |
| history_store | `hydra_history_store.py` | canonical OHLC sqlite (`hydra_history.sqlite`) for backtest/research — not for trading decisions |
| tape_capture | `hydra_tape_capture.py` | CandleStream → history sqlite writer; bounded queue, drops on full (never stalls the tick) |
| kraken_trades | `hydra_kraken_trades.py` | sqlite of every Kraken fill (`hydra_kraken_trades.sqlite`) — accounting/P&L truth, ≠ order journal |
| walk_forward | `hydra_walk_forward.py` | anchored quarterly folds + paired Wilcoxon (Research Lab) |

## Env flags (kill switches and opt-ins)

| flag | scope | effect |
|---|---|---|
| `HYDRA_BACKTEST_DISABLED` | backtest | kill when `=1` only; worker pool off, WS rejects backtest msgs |
| `HYDRA_BRAIN_TOOLS_ENABLED` | brain | enables Anthropic tool-use for Analyst+RM (Grok stays text-only) |
| `HYDRA_QUANT_INDICATORS_DISABLED` | brain/quant | `=1` skips DerivativesStream + R1-R11 quant rules; Quant sees no funding/OI/CVD block and no force_hold from rules |
| `HYDRA_TAX_FRICTION_FLOOR_USD` | brain | Tax/fee friction floor in USD (default `50.0`; `hydra_brain.TAX_FRICTION_FLOOR_USD`). On a SELL that would realize a gain below the floor, the analyst prompt gets a soft advisory line — **advisory only, never a gate**. `=0` suppresses it; cutting a loss or banking a gain ≥ floor never triggers it. |
| `HYDRA_COMPANION_DISABLED` | companion | kill (no orb) |
| `HYDRA_COMPANION_PROPOSALS_ENABLED` | companion | default on; `=0` for no trade cards |
| `HYDRA_COMPANION_NUDGES` | companion | **default OFF**; `=1` opts in. Nudges fire on 1h regime flips (no measured edge) and each costs an LLM call; `start_hydra_companion.bat` (paper) turns them on |
| `HYDRA_COMPANION_LIVE_EXECUTION` | companion | **opt-in** real-order execution; **default OFF for money safety** |
| `HYDRA_POSTEDIT_HOOK_DISABLED` | tooling | silence hook during heavy refactors |
| `HYDRA_RM_FEATURES_DISABLED` | rm_features | `=1` skips engine-internal feature computation in `_build_quant_indicators`; instant rollback without redeploy. Default off (features enabled). |
| `HYDRA_ORDER_REPRICE_S` | execution | Seconds a working order may rest before it is eligible for re-pricing. Default **`900`**; `=0` disables. Cancels only when the touch is also `HYDRA_ORDER_REPRICE_BPS` beyond the limit; the engine re-decides next tick (`_reprice_stale_resting`). |
| `HYDRA_ORDER_REPRICE_BPS` | execution | Minimum distance (bps) between a working order's limit and the current touch (bid for BUY, ask for SELL) before a re-price cancel. Default **`15`**. |
| `HYDRA_QUOTE` | config | Fallback quote for `--pairs auto` (`USD`/`USDC`/`USDT`). `--quote` > env > `DEFAULT_QUOTE` (USD). If that pool is unfunded, cores switch to the largest funded stable. Explicit `--pairs` is unchanged. |
| `HYDRA_BRIDGE_TRADING` | agent | `=1` lets the SOL/BTC bridge open positions. Default off: it only drains |
| `HYDRA_TREND_OVERLAY` | engine | **Default on**: the daily trend decides (`docs/TRADE_PLAN.md`). `=0` returns every pair to the hourly engine, which has no measured edge |
| `HYDRA_TREND_TARGET_VOL` | engine | Yearly volatility, in percent, at which a position reaches the full cap. Default `30` |
| `HYDRA_AUTO_SATELLITES` | agent | `=1` makes `--pairs auto` also trade the other coins you hold, except ZEC, each with an equal share of the cash BTC and ETH use. Default off (`research/EVIDENCE.md`). A pair left out while Hydra still holds a position or has an order in it stays loaded for exits only (`pairs_left_to_exit`); once it is sold, a start gives its cash to the BTC and ETH books that are flat, as it does a deposit |
| `HYDRA_AUTO_QUOTE` | agent | Forces the quote of those extra pairs (`USD`/`USDC`/`USDT`). Default unset: prefer USDC when funded, else `--quote`/`HYDRA_QUOTE`. USD stays required for USD-only listings (e.g. NIGHT/USD). |
| `HYDRA_TAPE_CAPTURE` | history | `=1` (default) wires CandleStream candle-close pushes into a bounded-queue writer that upserts to `hydra_history.sqlite` (`source='tape'`). Set `=0` to disable (e.g. paper-mode tests on a shared DB). |
| `HYDRA_HISTORY_DB` | history | Path override for the canonical OHLC store. Defaults to `hydra_history.sqlite` in the working directory. Used by the agent (tape capture), `tools/refresh_history.py`, and the SqliteSource backtest path. |
| `HYDRA_WSL_DISTRO` | cli | WSL distribution name for all `kraken` CLI invocations. Defaults to `Ubuntu`. Override if your distro is named differently (e.g. `Ubuntu-24.04`). Single source of truth: `hydra_kraken_cli.WSL_DISTRO`; isolated modules read the env var directly. |
| `HYDRA_FRICTION_GATE_DISABLED` | engine | `=1` drops the hourly engine's fee check on buys (expected move of at least twice the round trip cost). The daily trend does not use it |
| `HYDRA_HOLD_THROUGH` | engine | Hourly engine only. **Default on**: buy only in TREND_UP at 0.65 or more, sell on a downtrend, ride through mild sells |
| `HYDRA_FEE_DEDUCTION_DISABLED` | agent | `=1` reverts fee-true accounting (v2.27): confirmed fills debit `lifecycle.fee_quote` from the engine's quote balance exactly once (idempotent via `lifecycle.fee_applied`). Default off (fees deducted). |
| `HYDRA_WS_HOST` | dashboard | Dashboard WS bind address. Default **`127.0.0.1`** (v2.32.1). Auth, not the bind, protects account state (WS auth invariant). `=0.0.0.0` only behind an auth-terminating proxy. |
| `HYDRA_WS_AUTH_GRACE_S` | dashboard | Seconds an unauthenticated socket may stay open before the reaper closes it (`1008 auth required`). Default **`10`**. Unauthenticated sockets already receive nothing. |
| `HYDRA_CLI_LEGACY_SECRET_EXPORT` | cli | `=1` restores pre-v2.32 interpolation of `KRAKEN_API_KEY`/`KRAKEN_API_SECRET` into the `bash -c` string — visible in `wsl` argv via `ps`/procfs. Default off: secrets go through the child ENVIRONMENT + `WSLENV` (`KrakenCLI.forward_credentials`, shared by the REST wrapper and the long-lived `hydra_streams.BaseStream` subprocesses). Multi-tenant path only. |
| `HYDRA_PRODUCTION` | dashboard | `=1` → WS clients must authenticate with a JWT (production mode). Default `0`: per-process token (`hydra_ws_token.json`). |
| `HYDRA_WS_PORT` | dashboard | Dashboard WS port. Default `8765`. |
| `HYDRA_HOME` | cli/dashboard | **Opt-in, unset by default.** Root for per-account profiles: `HYDRA_HOME/profiles/<account>/<mode>/`. `hydra run` requires it for paper/live. When set in the agent's environment, an engine started from Settings uses that account's own profile. Unset: every path is the legacy repo layout. |
| `HYDRA_STATE_DIR` / `HYDRA_STATE_MODE` | agent | Set by `hydra run` and the Settings launcher, not by hand. `state_dir_for_mode` uses `HYDRA_STATE_DIR` only when `HYDRA_STATE_MODE` names this agent's mode (`demo` shares the paper slot), so a child in another mode never inherits it. The Settings launcher strips both from a child's environment. |
| `HYDRA_MCP_WS_URL` | mcp | Agent WS the MCP server reads. Default `ws://127.0.0.1:8765`; the token file for that port is read from `HYDRA_WS_TOKEN_DIR` or the repo root. |
| `HYDRA_IGNORE_STATE_MARKER` | tests | `=1` makes the repo layout ignore a `hydra migrate` marker. Set by the root `conftest.py` and the live harness so test agents never follow it into an operator's live profile. Never set it on a real agent. |
| `HYDRA_WS_TOKEN_DIR` | dashboard | Directory the WS token files are written under (`hydra_ws_token_<port>.json`, plus the legacy `hydra_ws_token.json` on 8765, each in `.`, `dashboard/public/` and a built `dashboard/dist/`). Default: the working directory. The root `conftest.py` points it at a temp dir so a test run never rewrites a running dashboard's token. |
| `HYDRA_DEBUG_TOOLS` | brain | `=1` prints the full traceback when a brain tool-use call throws (default: one-line message, engine fallback). |
| `HYDRA_BRAIN_JSONL` | brain | Path override for the per-call brain decision log (default `hydra_brain.jsonl` beside `hydra_brain.py`; the parent dir is created if missing). |
| `HYDRA_DEMO_EXPORT` | agent | `=1` keeps demo-mode export dumps (default: cleaned up). |
| `HYDRA_NO_DOTENV` | companion | `=1` skips the companion subsystem's `.env` loading. |
| `HYDRA_ENV_PATH` | auth | Env file the agent may load. Settings does not write API keys into it. A Kraken or AI key saved on the account replaces the same name from this file; a name already set in the process environment is left alone. Unset: the repo `.env` when that file exists, otherwise `<runtime>/.env`. Never commit. |
| `HYDRA_AUTH_DB_PATH` / `HYDRA_AUTH_STATE_PATH` | auth | Override `hydra_users.db` / `hydra_auth_state.json` when that file exists. A value that names a missing file does not hide a profile already in the repo or the runtime directory. Unset: the repo file when it exists, otherwise the same name under the runtime directory. |
| `HYDRA_JWT_SECRET` / `HYDRA_ENCRYPTION_KEY` / `HYDRA_ADMIN_PASSWORD` / `HYDRA_NEW_USER_PASSWORD` | auth | Secrets: JWT/encryption keys (env overrides the persisted state file); admin seed + new-user passwords. See `hydra_auth.py` docstring. Never commit. |

## Idle cash

BTC and ETH use at most the position cap, so most of the account is cash.
Paying it is worth 1.4 to 2.6% a year (`research/EVIDENCE.md`). You set
either one up yourself; neither changes a trade decision.

**A. Keep most of it in T-bills, elsewhere.** Put 42% of the money on Kraken,
set the position cap to 95%, and hold the rest in 3-month T-bills or a fund of
them. Together that is the default 40% cap. Move money only when Kraken's share
leaves 37–47%. The dashboard sees only the Kraken part, so its drops look about
2.4 times larger than those of the whole.

**B. Hold it as USDC with Kraken Stablecoin Rewards.** Convert the dollars to
USDC, set `HYDRA_QUOTE=USDC`, and turn on Stablecoin Rewards in Kraken's
settings; BTC and ETH then trade against USDC. Hydra reads the balance Kraken
lists as `USDC.F` as cash it can spend. [Kraken's
page](https://support.kraken.com/articles/stablecoin-rewards) (10 December
2026) gives up to 2.00% a year, or 4.25% with Kraken+. The rate can change, not
every country has it, and USDC is not an insured deposit.

## State files

Operating Rule 2: find the owner here and stop it before editing its state.

| id | path | ownership / notes |
|---|---|---|
| trading_prefs | `hydra_preferences.json` (live: repo root; paper and demo: `.hydra-paper/`) | owner `agent` (`save_trading_prefs` from Settings, read at start). `position_cap_pct` 10–95, or null for the mode's preset. Older `drawdown_limit_pct` and `cancel_orders_on_exit` are ignored. gitignored |
| snapshot | `hydra_session_snapshot.json` | atomic `.tmp → os.replace`; `--resume` target; embeds v2.18.0 `derivatives_history` (OI + mark-price deques, rehydrated with 30 min staleness gate). Same-base stable remap on resume when triangle is None (BTC/USD → BTC/USDC); journal pair fields stay on the market they traded. `portfolio_drawdown` is the measured record (`basis: engine_books`) |
| profiles | `$HYDRA_HOME/profiles/<account>/<mode>/` | **opt-in**; owner `agent` for that profile (via `HYDRA_STATE_DIR`): the same files as the legacy layout (snapshot, rolling journal, backfill, params, exports, `hydra_agent.lock`). Stop that profile's agent before editing (Rule 2). Live state is not migrated automatically; `hydra run` and Settings refuse an empty live profile while repo-root live state exists |
| state_moved | `hydra_state_moved.json` (repo root for live, `.hydra-paper/` for paper) | owner `cli` (`hydra migrate --apply`); JSON `mode`, `to`, `account`, `moved_at`, `files`, `backup`. The repo layout follows it (`hydra_platform.legacy_state_dir`, `hydra_agent.state_dir_for_mode`), so `start_hydra` resumes the moved state instead of starting flat. To undo: stop the agent, copy the files back from `backup`, delete the marker. gitignored |
| session_exports | `hydra_orders_<ts>.json`, `competition_results_<ts>.json` | owner `agent` at shutdown; written to the mode's state dir (live: repo root; paper: `.hydra-paper/`; a profile's dir); no order dump for a session with no orders; demo writes none unless `HYDRA_DEMO_EXPORT=1`; gitignored |
| order_journal | `hydra_order_journal.json` | written before each order is sent, on Kraken's reply, and every tick; gitignored |
| paper_state | `.hydra-paper/` | owner `agent` in `--paper`/`--demo`: that mode's snapshot, rolling journal, backfill and `hydra_params_<pair>.json`; never read by live (`state_dir_for_mode`); gitignored |
| params | `hydra_params_<pair>.json` | saved hourly-engine settings of a pair; read at start and by the Research tab; `--reset-params` deletes them; gitignored |
| errors_log | `hydra_errors.log` | tick try/except writes here with full traceback; loop continues |
| brain_log | `hydra_brain.jsonl` | owner `brain`; one JSON line per brain call for brain-vs-engine A/B review; path via `HYDRA_BRAIN_JSONL`; gitignored |
| companion_memory | `.hydra-companions/memory/{user}_{companion}.jsonl` | per-companion distilled facts; local JSONL, authoritative, 4KB LRU budget; gitignored |
| experiments_store | `.hydra-experiments/` | owner `experiments`; `presets.json` bootstraps from code on first init (delete to regenerate) |
| lab_cache | `.hydra-lab/` | owner `strategy_lab`; downloaded public daily bars; safe to delete; gitignored |
| history_db | `hydra_history.sqlite` | owner `history_store`; `tape_capture` upserts `source='tape'`; path via `HYDRA_HISTORY_DB`; gitignored |
| kraken_trades_db | `hydra_kraken_trades.sqlite` | owner `kraken_trades`; fill ledger-of-truth; gitignored |
| agent_lock | `hydra_agent.lock` (live, repo root), `.hydra-paper/hydra_agent.lock` (paper) | owner `agent` (`hydra_agent._hold_agent_lock` → `hydra_platform.write_agent_lock`, removed at exit); JSON `pid`, `host`, `mode`, `ws_port`, `user`. **Advisory**: boot only warns on a held lock; the Settings launcher (`_handle_start_agent`) refuses a mode whose lock another live PID holds. Demo takes none. A stale file (dead PID on this host) reads as free; delete it by hand only when no agent is running. gitignored |
| auth_secrets | `hydra_users.db`, `hydra_auth_state.json`, `hydra_ws_token.json`, `hydra_ws_token_<port>.json` | owner `auth` (users/state, created on first use, not at import; the DB is 0600) + `ws_server` (tokens: one file per WS port; only 8765 also writes the legacy name; the repo-root copies hold the LOCAL token (owner file access, never served), `dashboard/public` and `dist` the BROWSER token (served over HTTP; needs a signed-in viewer); a non-default port removes its own files on stop); **secrets**; gitignored. `.env`, `hydra_users.db`, and `hydra_auth_state.json` stay in the repo when that file is already there. A path variable that names a missing file does not hide them, and install does not copy or delete them. When the repo file is absent, the launcher points `HYDRA_ENV_PATH`, `HYDRA_AUTH_DB_PATH`, and `HYDRA_AUTH_STATE_PATH` at the per-user runtime directory: Windows `%APPDATA%\Hydra`, Linux and macOS `$XDG_CONFIG_HOME/hydra` or `~/.config/hydra`. `hydra_ws_token.json` stays a per-process file in the repo |
