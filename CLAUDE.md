# CLAUDE.md: rules for changing HYDRA

A change to a module, launcher, env flag, state file, safety rule, CI gate or
version site updates its doc in the same commit: tables in
`docs/REFERENCE.md`, path-scoped rules in `.claude/rules/`, this file for the
rest. One fact lives in one place; link to it.

## Working rules

1. **Partition big reviews.** Full repo: `/audit`. Over about 20 files: split
   it into 3–4 parts and rate findings HIGH, MED or LOW.
2. **Stop a process before editing its state.** Owners are in
   `docs/REFERENCE.md`. Edit the snapshot and the journal together.
3. **Say "verified" only after running the check in the same turn**, with its
   output.
4. **Re-read your own diff, twice where money moves** (engine, agent, rules,
   streams, CLI, sizing, journal, balances).
5. **Bump every version site in one commit** (list below).
6. **Prove a trading claim before shipping it.** New ideas go through
   `python -m tools.strategy_lab test`, on coins they were not designed on.
   Read `research/ledger.json` first: a failed idea is not retried unchanged.
7. **A test earns its place** by failing when the behavior breaks. Extend a
   nearby test before adding one, and delete one that nothing depends on.

## Project

- Spot trading agent for Kraken. It holds BTC/USD and ETH/USD while the daily
  trend is up and cash otherwise: `docs/TRADE_PLAN.md`. Do not claim more than
  `research/EVIDENCE.md` does: managed crypto exposure, not proven alpha.
- One `HydraEngine` per pair, no shared state. The engine is standard library
  only.
- `--pairs auto` trades BTC and ETH in the funded stable quote. Other held coins
  need `HYDRA_AUTO_SATELLITES=1` (never ZEC): each takes an equal share of the
  cash. A pair left out with an open position or order stays loaded, exits only.
- kraken-cli is pinned to v0.4.1. Windows runs it through WSL
  (`HYDRA_WSL_DISTRO`), Linux and macOS from PATH.
- Dashboard WS :8765, Vite :3000 (strict port). Python 3.11+.
- **Version pin:** v2.39.0

## Never break (HIGH severity)

Mechanism and history: `.claude/rules/execution.md`, `derivatives.md`,
`dashboard-ws.md`, `backtest-evidence.md`.

**Orders**
- Spot only. Limit post-only, never market. At least 2 s between REST calls.
- Futures data is a signal input; nothing trades derivatives.
- The MCP server and the companions have no order path. A
  companion trade needs the user's confirm and is paper unless
  `HYDRA_COMPANION_LIVE_EXECUTION=1` (default off).
- One resting order per pair. An ambiguous placement stays `PLACED`, never
  `PLACEMENT_FAILED`. Fills replay at the exchange's average price.
- Never cancel an order Hydra did not place: no cancel-all, no exchange-side
  timer. Exits and crashes leave resting orders alone; an order is on disk
  before it is sent, so a restart finds it.

**Decisions**
- A pair with 210 completed daily closes trades the daily trend alone. The AI,
  R1–R11, coordinator and hourly signals cannot open, resize or close it.
- Only completed UTC days decide. A test compares the engine with an
  independent copy of the rule.
- Without the history, a pair does not enter. **Exits always work**: warm-up,
  `tradable=False`, `exit_only`, confidence and fees gate entries only.
- **No drawdown kill switch.** Drawdown is measured, never acted on. Do not
  add a halt back without evidence that beats `research/EVIDENCE.md`.
- With the trend off (`HYDRA_TREND_OVERLAY=0`), the rules run with or without
  the AI, and the AI may veto or exit but never open.

**Money**
- Equity reads gross balance; anything spendable reads free balance through
  `_get_real_quote_balance`. An engine sizes only from its own quote.
- The position cap applies after every multiplier. Depositing or withdrawing
  is not a gain or a loss (`_reseed_engine_cash`).
- Fees come from the account's own tier (`_apply_fee_tier`); backtests assume
  40 bps a side.

**State and access**
- Paper and demo write under `.hydra-paper/`, never to live state.
- Snapshot whenever the book changes. `_journal_for_persistence` is the only
  way to disk; `_trim_journal` never drops a `PLACED` row.
- The dashboard starts live only for an admin who confirms, and never beside
  another live agent. An unauthenticated socket gets no data.
- Secrets are never committed: `.env`, `hydra_users.db`,
  `hydra_auth_state.json`, `hydra_ws_token*.json`.

**Math**
- RSI and ATR use Wilder smoothing; Bollinger uses population variance.
- Backtest pairs align on timestamp, not index. No decision reads a later bar.

## Test and release

```bash
python -m pytest tests -q -n 4
python tests/live_harness/harness.py --mode mock      # any order-path change
ruff check . && ruff format --check .
cd dashboard && npm run lint && node --test src/liveDisplay.test.js && npm run build
```

CI (`.github/workflows/ci.yml`) runs these on Python 3.11 and 3.12, plus
`watermark-gate` (no AI trailers, banners or invisible characters) and
`secret-file-gate` (no function writes an exchange key to a file). Never merge
with red or pending CI. `/release` runs the cycle: branch, tests, PR, CI,
merge, signed tag, GitHub release.

**Version sites:** `CHANGELOG.md` header, `dashboard/package.json`,
`dashboard/package-lock.json` (two), `dashboard/src/App.jsx` footer,
`hydra_agent.py` `_export_competition_results`, `hydra_backtest.py`
`HYDRA_VERSION`, the pin above; then `git tag -s` and `gh release create`.
`python scripts/check_release_alignment.py --check-tag --check-gh-release`
must pass. MINOR for material changes, PATCH for fixes.

## Launchers

| Script (`.bat` and `.sh`) | Starts |
|---|---|
| `start_hydra` | Live watchdog: `--pairs auto --mode competition --resume`. Keep these flags |
| `start_all` | Dashboard and the live watchdog, after a 10 s cancel window |
| `start_dashboard` | Dashboard only |
| `start_demo` | Dashboard and an offline demo |
| `start_hydra_companion` | Paper mode with companions |

`install.sh` / `install.ps1` make `.venv`, install, and write the desktop
shortcut (`hydra shortcuts --apply`). `hydra doctor` checks a setup without
changing it. When default pairs change, check the launchers by hand.

## Windows

- Use Git Bash. Write files as UTF-8. Escape parentheses inside `.bat` blocks.
- Measure intervals with `time.monotonic()`.
- `kraken` calls that go nowhere usually mean the wrong distro: `wsl -l -v`.
- `.gitattributes` keeps `.sh` as LF and `.bat` as CRLF.
