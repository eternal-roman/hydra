# Changelog

All notable changes to HYDRA are documented in this file.

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

---

## [2.39.0] — 2026-12-28

### Changed

- **Deposits and withdrawals count while a position is open.** Hydra ignored them
  until both coins were sold and the agent was restarted. A running agent now
  books one on its next tick, or once a resting order settles. A stopped one
  books it at the next start with no order resting. A deposit is shared equally
  between the pairs and a withdrawal shrinks each pair's cash by the same factor.
  No order is sent for it: the next entry or 30-day re-size uses the new cash. It
  is not profit or loss, in the dashboard or in the exported results.

### Fixed

- A failed balance read at start no longer cuts a restored flat pair to its share
  of the `--balance` default ($100).
- A restart while a sell rests no longer takes its expected proceeds out of the
  other pair's cash.

## [2.38.3] — 2026-12-28

### Fixed

- **Paper mode places orders on a new machine.** Each one went through
  `kraken paper`, which refuses until `kraken paper init` has run and then
  rejects orders its own $10,000 cannot cover. Hydra already made the fill
  itself, so the call is gone.
- **A placed order keeps Kraken's order number.** kraken-cli 0.4.1 returns it
  under another name. The next tick recovered it for the agent's own orders, but
  a companion ladder could not cancel its orders at its price floor.
- **The dashboard shows a running agent at once.** It stayed blank until the next
  tick, up to five minutes, because the state arrived before the sign-in reply.
- **Ctrl+C stops the agent in seconds.** It waited for the next tick. Under
  `hydra run`, it killed the agent before the state was saved.
- A refused order shows Kraken's reason, not only "api".
- Keys from `.env` no longer show as "No Kraken keys are saved" while the agent
  is connected with them. With no key at all, the account panel says so instead of
  "Kraken rejected the API key".
- **The first dashboard page finds the agent by itself.** The launchers open it a
  few seconds before the agent answers, and it kept saying "Cannot reach the login
  server" until a reload.
- Switching from the demo to paper or live without kraken-cli says so. The
  dashboard used to wait on an engine that had already exited.
- The footer no longer says "Real money at risk" before an engine has answered.
- README no longer says the companions propose trades. Nothing asks them to.

## [2.38.2] — 2026-12-28

### Fixed

- **Cash and coins earning Kraken Rewards can be traded.** Kraken lists them as
  `USDC.F` or `XBT.F`, and Hydra read them as staked. With its cash on Rewards
  it saw no money and placed no orders.
- **Decisions use the 720 daily closes Kraken sends, not the last 420.** The
  shorter history put the 100-day average slightly off the tested rule, and
  2 of 6,364 daily decisions on BTC and ETH came out differently.
- Evidence: 131 of the 286 coins are since dropped, not 130. With the missing
  one (QUICK), the trend's worst drop on that group is 16.0%, not 10.7%, and
  its yearly return 3.6%, not 4.5%.

### Removed

- The startup notice about a drawdown limit saved by an older version. The
  limit is still ignored. Three tests that guarded nothing on their own.

## [2.38.1] — 2026-12-27

### Fixed

- **A lost reply no longer strands an exit or buys twice.** When Kraken's answer
  to an order never arrives, Hydra now asks Kraken for that order after three
  minutes. It used to trust a quiet stream, which looks healthy even offline: a
  long outage could place the order again, and a restart could leave an exit
  unsent and the coins unsold.
- **An order is on disk before it is sent**, so a Hydra killed while waiting for
  the reply still finds it.
- **Daily closes reload from Kraken once a day**, not only at start. A computer
  asleep across midnight kept a wrong or missing close until the next restart.
  On BTC and ETH tape, three days asleep led to a wrong decision within a month
  14% to 21% of the time.
- A resting buy is cancelled when the trend is off, also after a crash.
- A fully filled entry starts its 30-day re-size clock.
- One order still waiting for its id no longer blocks the restart check on the
  others.
- `strategy_lab review` measures slippage from the daily close decided on. It
  compared each fill with its own limit price, so it always read about zero.

### Changed

- New ideas are also judged on ten coins that Binance has since dropped.
- The trend rule was re-tested on 286 more coins, 130 of them dropped. It held;
  `research/EVIDENCE.md` has the numbers and their limits.

### Removed

- The 10 to 20 bps discount on SOL buys and `HYDRA_BUY_OFFSET_DISABLED`. At 20
  bps it sat beyond the 15 bps re-price limit, so the order was cancelled and
  placed again every 15 minutes.

## [2.38.0] — 2026-12-27

**Before you update a live agent.** Hydra traded almost nothing before this
release (7 BTC round trips in nine years of tape). It will now buy when the
daily trend is up, and it may re-size a position you already hold on its first
tick. The position cap in Settings is the risk dial. `HYDRA_TREND_OVERLAY=0`
returns to the hourly engine.

### Changed

- **The daily trend decides.** A pair with 210 completed daily closes enters,
  re-sizes and exits on its daily trend alone, once a day. The AI, R1–R11, the
  coordinator and hourly signals no longer touch it. This brings back the daily
  engine that 2.37.0 removed, without the hourly exit that ruined it. Results
  on seven unseen coins, and their limits: `research/EVIDENCE.md`.
- **Size is equity × position cap × volatility scale**, re-sized every 30 days.
  The cap is set in Settings (10–95%).
- **The forming day no longer counts.** Decisions used to flip inside the day.
- **Fees come from the account's own tier.** Kraken's base maker fee has been
  40 bps since 2026-07-09; Hydra assumed 16. Backtests now assume 40.
- Order minimums match Kraken's current values.

### Removed

- **The drawdown kill switch**, its Settings dial and
  `HYDRA_RESET_CIRCUIT_BREAKER`. A saved limit is ignored with a notice, and an
  account it had halted trades again. On tape the halt cost return on
  most coins, and most of it at a 60% cap.
- **Cancel all orders on exit**, its Settings switch and
  `KrakenCLI.cancel_all`. The live test harness now cancels only its own orders.
- **Kraken's crash timer** (`cancel_after`). After a crash it cancelled every
  open order on the account, yours included. An order Hydra left open now stays
  open and can fill while Hydra is down; the restart picks it up.
- **The order-flow heartbeat**: the `heartbeat/` package, its dashboard meter,
  launchers, AI prompt line, `hydra_research_status` MCP tool and
  `HYDRA_*HEARTBEAT*` flags. It never showed trading value. Data already in
  `heartbeat/data/` is left on disk.
- **The S3 bounce and the paper flywheel**, with `HYDRA_S3_*`. S3 loses money on
  seven unseen coins.
- **The self-tuning loop.** It moved each setting toward its mean over winning
  trades, but every trade carried the same value, so in 1,000 simulated trades
  nothing changed. Saved `hydra_params_<pair>.json` files still load.
- `HYDRA_TREND_CONVICTION_SIZING`, UTC session weighting of confidence, and
  `scripts/go_live_gates.py`.

### Added

- **`tools/strategy_lab.py`** judges an idea on unseen coins, records the
  verdict in `research/ledger.json`, and will not re-run a failed one.
  `review` compares live fill costs with the assumed 50 bps a side.
- **Trade plan panel** on the dashboard: the price that flips the next
  decision, invested and target share, and the next re-size date.

### Fixed

- **An accepted order is on disk at once.** It used to be saved at the end of
  the tick, so a Hydra killed in between forgot it and could buy twice.
- **The live test harness no longer touches live state.** It moved the journal
  and snapshot aside for each run, and a killed run left them there.

### Maintenance

- Tests cut from 1,830 to 905. On 710 seeded bugs held back from the choice, the
  smaller suite caught 95% of those the old one caught; the tests that caught
  the rest were put back.
- Docs cut to one file per subject.
- Dependencies: anthropic 2.18, openai 3.66, cryptography 51.0.1, passlib 1.9.6,
  vite 8.4, eslint 10.17, @vitejs/plugin-react 6.4, @types/react 19.3.4.

## [2.37.1] — 2026-11-29

### Fixed

- **Each mode control is its own beveled box (`ModeToggle`, `index.css`).** LIVE, PAPER, and DEMO no longer share a border, so selecting one does not leave an outline on the others.
- **A missing secret path no longer hides the profile that exists (`active_secret_path`).** An override wins only when that file is already there. A path that names nothing falls through to the repo profile, or to this host's runtime directory when the repo has none. `hydra setup` and the launcher export follow that same path. A reinstall does not copy or delete the profile.
- **This machine can list saved sign-in names (`local_profiles`).** The card fills the username and leaves the password empty for the browser password manager. Reset, first-run entry, and adding a non-admin user stay on loopback. A remote socket gets a fixed reply and never reaches those handlers.
- **The dashboard handshake comment matches the wire.** On accept, the server replays the last tick before `auth_ack`. The client drops that replay, so a sign-in after a tick has been published waits for the next broadcast.

## [2.37.0] — 2026-11-29

### Added

- **Portable Hydra Trader desktop and menu shortcuts (`hydra shortcuts [--apply]`, `hydra_platform.py`, `install.sh`, `install.ps1`).** Creates a single `Hydra Trader` entry pointing at this checkout on Windows (Desktop + Start Menu `.lnk` with `favicon.ico`), Linux (Desktop + XDG applications `.desktop` with `favicon.png`, `Terminal=true`, and GNOME trust metadata), and macOS (`~/Applications/Hydra Trader.app` + Desktop bundle), removing or retargeting older verified Hydra launchers without touching unrelated apps.
- **Settings-controlled trading limits (`hydra_preferences.json`, `SettingsTab.jsx`).** Drawdown limit (dial 5–50%, default **off**) and cancel-resting-orders-on-exit (default **off**) live in Settings per state directory. Turning the drawdown limit off clears any saved halt; setting a limit sticky-halts BUYs and flattens open books at that threshold. Extracted `SettingsTab.jsx` from `App.jsx` and surfaced the daily trend overlay badge on each pair card.

### Changed

- **LIVE, PAPER and DEMO are one switch with a confirm.** The control is on the login screen, in the header, and in Settings. The login choice defaults to the engine already running. Choosing the mode this dashboard is already attached to follows that engine. `start_agent` for that mode returns `already_attached` and does not start a second process on the same snapshot and journal. PAPER and DEMO still start their own engine. Live still needs an admin, and the switch sends the word `LIVE` only after the operator confirms. A directory held by another process is still refused.
- **Live and paper show the Kraken account, and say why when they cannot.** A failed balance read used to leave the account panel empty for the rest of the session. The card now shows the Kraken error (a rejected key, or a temporary lockout). Hydra reads the account again after that lockout, and on a slow cadence after a good read, without reseeding engine cash. A healthy live balance stream still wins over another CLI read. Demo has no exchange account.
- **Clean shutdown disarms Kraken's Dead Man's Switch when cancel-on-exit is off (`hydra_agent.py`).** `_finalize_exchange_orders_on_exit()` runs once on signal shutdown or normal loop exit, calling `KrakenCLI.cancel_after(0)` when `cancel_orders_on_exit` is off so Kraken leaves resting orders working after the loop stops refreshing the timer.
- **Concurrency, migration, dashboard, and shortcut hardening:** synchronized engine drawdown-limit updates with `HydraEngine._breaker_lock`, cleared stale `_cached_free_balance` on CLI read failure (while preserving empty `{}` when 100% is on hold), included `hydra_preferences.json` in `hydra migrate`, gated `_already_attached` on viewer permission, unblocked non-admin mode switching on `engine_not_yours`, forced reconnect/token refresh on same-port child replacement, tightened `is_hydra_launcher_shortcut`/`is_hydra_mac_app` and Freedesktop `.desktop` escaping, and restored additive v1 → v2 `HistoryStore` upgrade compatibility.

### Removed

- **The paper flywheel trend book is BTC/USD only.** SOL is withdrawn from the daily trend path, there is no carry book (`tools/carry_backtest.py` removed), any saved carry notional clears to cash, and `tools/flywheel_validation.py` replays BTC only.
- **The daily trend sleeve engine is gone.** Removed `Strategy.TREND`, `HYDRA_TREND_SLEEVE`, its gate, and `run_strategy_gate.bat`. Every pair stays on the 1h rails engine; the daily ensemble remains only as the trend overlay filter on that engine.
- **Retired legacy migration code, unused backtest reviewer plumbing, and dead tombstones** across `hydra_agent.py`, `hydra_backtest_server.py`, `hydra_experiments.py`, `tests/`, and `tests/live_harness/`.

## [2.36.0] — 2026-11-29

The 2026-11-28 end-to-end audit release: every HIGH and MEDIUM finding fixed (H4 in an interim form, M5 and M12 in part), 16 of 18 LOW fixed (L14 did not reproduce; L18 is open), and the first increment of the audit spec's three tracks: install and profiles, AI and agent connections, and the visual system. Live trading behaviour and the state layout change only when the operator opts in (`HYDRA_HOME`, `hydra migrate --apply`). Regression tests: `tests/test_account_hardening.py`, `tests/test_first_run.py`, `tests/test_profiles.py`, `tests/test_mcp.py`, `dashboard/src/liveDisplay.test.js`.

### Security: money and access

- **H1: Settings can no longer start a live engine by accident.** "Start Hydra Agent" defaulted to a LIVE child with the saved key and no prompt, from any account, even from a demo session. `start_agent` now takes a mode (`paper` default, `demo`, `live`). Live needs the admin role read from the users DB, the typed word `LIVE`, and a live state directory no other agent holds. A request that names no mode starts paper. Any mode is refused when this process, a child it started, or another process's `hydra_agent.lock` already uses that mode's snapshot and journal. The child is `sys.executable` running this checkout's `hydra_agent.py` by absolute path. Stop asks it to shut down through its own handler (SIGTERM, or CTRL_BREAK_EVENT on Windows, which the agent now traps), so it cancels resting orders first. The panel shows a mode picker, a typed confirmation for live, Stop, and Back to the main engine.
- **H2: a second agent no longer locks the dashboard out.** Each agent writes `hydra_ws_token_<port>.json`; only 8765 also writes the legacy `hydra_ws_token.json`. The dashboard fetches the token for the port it follows, and it retries a just-started agent with backoff (5 tries) before reverting. A non-default port removes its own token files on stop. Verified in a browser: launch a demo child, reload, still connected.
- **H3: usernames are unique case-insensitively.** `Auditor` could be created beside admin `auditor` and then sign in as the admin with the admin's password, and `reset-password bob` rewrote `BOB` too. New databases get a `COLLATE NOCASE` column, older ones a unique NOCASE index. A lookup takes the exact-case row or the only match, never an ambiguous one, and every write goes by row id. A legacy database that already holds case-only duplicates keeps working: it logs the names once, and each signs in only with its exact spelling.
- **H4 (interim, ahead of v2.36 profiles): a non-admin account no longer sees the owner's engine.** Signed in as a role=user account, the dashboard showed the owner's balances, fills, journal and companion transcripts, because one per-process token unlocked everything. A browser socket now also needs a JWT for an account that may view that engine: an admin, or the account a Settings-started engine runs for (`--user`). Anyone else gets a banner and the Settings tab: they can manage their own keys and password and start their own demo or paper engine, and they never receive state. Companions use the engine's own account (the operator's engine keeps `local` and its transcripts), never a client-supplied `user_id`. A legacy install whose only account has role `user` still sees its own engine. Non-browser token clients are unchanged. Verified in a browser.
- **Security review of this release (two Medium findings, fixed).** (1) The H4 view check let any client that sent no `Origin` header skip the account check, so a non-admin could fetch the served token (or, in production mode, use their own JWT) from a script and read the operator's state. The repo-root token files now hold a separate **local** token that alone skips the check (owner file access: CLI, `hydra_mcp`, tests). The token the dashboard serves over HTTP is a **browser** token that always needs a signed-in viewer, and the Origin header no longer decides anything. (2) An engine started from Settings for a non-admin inherited the operator's environment, re-read the operator's `.env` and loaded the admin's saved profile, so it ran on the operator's Kraken and AI keys and showed the operator's real balances. Such an engine now inherits no credential, does not read the `.env`, and loads only that account's own keys (`hydra_auth.prepare_account_environ`; with no saved Kraken key it runs without exchange credentials). The CodeQL clear-text-logging alert on the CLI password message is also fixed.
- **L16: one sign-in error, and a throttle.** An unknown name and a wrong password get the same message. Five failures for a name within 120 s lock that name out until the window clears, checked before the password. An unknown name costs the same bcrypt time as a real check.

### Fixed: accounts and test isolation

- **M1: importing `hydra_auth` writes nothing.** The users DB and the auth state file (JWT secret, Fernet key) are created on first use instead of at import, and the DB is chmod 0600. A bare `pytest` planted both in the repo root, where the agent then preferred them to the per-user directory. The root `conftest.py` now points the auth files, the WS token files (`HYDRA_WS_TOKEN_DIR`, new) and the brain log at a temp directory, so a test run cannot rewrite a running dashboard's token either.
- **M2 and M3: one credential rule everywhere.** `hydra_auth.username_ok` and `password_problem` (8 or more characters, at most 72 bytes) apply to setup, add-account, password change and both CLI commands. Settings accepted a 1-character password and the CLI accepted `abc`. Add-account accepted `eve<script>` and `zed user`.
- **L2:** setup and Settings no longer mention Binance.

### Added: launch safety, demo launcher, CI

- `hydra_agent.lock` (repo root for live, `.hydra-paper/` for paper): an advisory marker each agent writes at boot and removes at exit. Boot only warns on a held lock and never refuses, so a stale file cannot keep the production watchdog down.
- **M10: `start_demo.sh` / `start_demo.bat`.** Dashboard plus an offline `--demo` agent: no keys, no kraken-cli, no orders, nothing saved. The README quick start leads with it. `start_all` (the LIVE production watchdog) now says so and waits 10 s, cancellable, before going live.
- **CI runs the `heartbeat/tests` (128) and `s3bounce/tests` (53) package suites** at the end of `engine-tests`, after `pip install -e heartbeat` (L17). They never ran in CI.

### Added: install and profiles

- **`hydra doctor`** (`hydra_cli.py`): one read-only screen of Python and packages, Node and the dashboard install, kraken-cli against the pin (WSL distro on Windows), which secret files are in use and their permissions, the encryption key, accounts (and case-only duplicates), agent locks, ports, and which AI provider keys are present. It never creates the users DB or the state file and never prints a secret. `--for paper|live` fails on what that mode needs (kraken-cli; a Kraken key for live). `--json` for scripts.
- **`pyproject.toml`**: `pip install -e .` installs the checkout and a `hydra` command. The version reads `hydra_backtest.HYDRA_VERSION`, so no new version site. `tests/test_profiles.py` keeps its module list and dependencies in step with the tree and `requirements.txt`.
- **Profiles, opt-in** (`HYDRA_HOME`, `hydra run --profile <account>/<mode>`): an agent's snapshot, journal, params, exports and lock move to `HYDRA_HOME/profiles/<account>/<mode>/` through `HYDRA_STATE_DIR`, which applies only to the mode in `HYDRA_STATE_MODE`. With `HYDRA_HOME` set, an engine started from Settings uses that account's own profile, so two accounts' paper engines no longer share a directory and conflicts are judged by directory. Live asks for `LIVE` unless `--yes`, refuses a held profile, and (in `hydra run` and Settings) refuses an empty live profile while live state is still in the repo root. Unset, nothing moves: the production launchers keep the repo layout.
- **`hydra migrate --account <name> [--home DIR] [--apply]`**: moves the repo layout's live state (snapshot, rolling journal, backfill, params, exports, legacy trade log) and `.hydra-paper/` into that account's profiles. It is a dry run unless `--apply`. It refuses while any agent holds a lock or :8765 answers (Operating Rule 2), refuses a target that already has a snapshot, and refuses a snapshot whose `paper` flag does not match its target. With `--apply` it backs up to `HYDRA_HOME/backup/<time>/`, copies, verifies, writes a `hydra_state_moved.json` marker, and only then deletes the originals. The repo layout follows the marker, so `start_hydra` keeps resuming the same state, now in the profile. The users DB, auth state, `hydra_history.sqlite` and the fill ledger stay where they are, and nothing is re-encrypted. Tests and the harness ignore markers (`HYDRA_IGNORE_STATE_MARKER=1`).
- **One-command install: `install.sh` and `install.ps1`, plus `hydra setup`.** The installer picks Python 3.12 or 3.11 (or uses uv), creates `.venv`, installs Hydra editable with its dev tools and the heartbeat package, then runs `hydra setup`. Setup installs the dashboard's npm packages when Node is present, creates `HYDRA_HOME` when set, says how to get kraken-cli (it never downloads a binary), and ends with `hydra doctor`. On Windows it says how to install WSL when it is missing. `install.sh` was run end to end on Linux. `install.ps1` has not yet run on Windows. The README quick start now leads with it.
- **L13: session exports go to the mode's state directory**, and a session with no orders writes no order dump. Paper no longer drops `hydra_orders_*.json` and `competition_results_*.json` into the repo root; live keeps writing them where it always has.

### Added: AI and agent connections

- **`hydra_mcp.py`: connect your own agent app over MCP** (audit section 7, mode B). Claude Code or Claude Desktop launches it over stdio, and it reads the running agent through its dashboard socket using the per-process token file. Your agent reasons on your own plan, and Hydra stores no provider key for this path. Six read-only tools: `hydra_status` (mode, balance, portfolio drawdown and breaker, per-pair regime, strategy, signal, position), `hydra_pair` (one pair's full state and its last 24 candles), `hydra_journal`, `hydra_research_status` (gate verdict, heartbeat, S3; display only), `hydra_trade_plan` and `hydra_dataset_coverage`. There is no order, engine-control or settings path, and `tests/test_mcp.py` greps for one, as the S3 and heartbeat surfaces are guarded. `python hydra_mcp.py --print-config` prints the `claude mcp add` line and the Desktop JSON. Verified end to end over stdio against a running demo agent. Paper proposals through MCP and Lab runs are next.
- **AI provider keys in Settings** (M5, rest). Settings → 5. AI (optional) saves an Anthropic or xAI key for the signed-in account, encrypted like the exchange keys (the plain-text column keeps only a masked hint such as `sk-ant-...wxyz`, and the ack never echoes the key). The agent loads it at start, for the operator or for the `--user` an engine runs for, and a variable already set wins. The same panel points to `hydra_mcp.py --print-config` for connecting an agent app with no key stored. State carries `ai_providers` (presence only). A key test call and model routing per companion remain.
- **L7: the AI chip.** The header's dead "ENGINE ONLY" pill is now a button that opens Settings and reads `AI: Anthropic` (brain), `AI: companions` (a key but no brain), or `AI: off`. Its tooltip no longer claims signals go "straight to the order layer": the R1-R11 guardrails run either way.

### Changed: visual system and layout

- **M11: the dashboard fits phone, tablet and desktop.** At 390 px it rendered the desktop layout with 554 px of horizontal overflow. Layout containers now carry classes with three breakpoints (under 600, 600 to 1023, 1024 and up): the header and tabs wrap, the tabs go full width with 44 px targets, stat tiles become a 2 x 2 grid, the sidebar drops below the pair cards under 1024 px, and pair-card columns wrap. Inputs are 16 px on phones so iOS does not zoom. Measured with Playwright: `scrollWidth <= innerWidth` at 390, 768 and 1440 px.
- **M14: one colour source, AA contrast.** `src/theme.js` holds the darker, more vivid palette from the audit (page `#030304`, panels `#0b0b0e`, a `raised` tier, brighter signal colours), keeps the old names as aliases, and writes every token to `:root` as `--hydra-*`. App.jsx no longer keeps its own palette copy, `index.css` no longer sets a third background, and an ESLint rule rejects hex colours outside `theme.js`. CI's dashboard job now runs lint and the node tests. HOLD is neutral slate instead of amber; the FX session chip uses info or dim, not warning or error colours. Muted text (`#8a8a96`, was 3.67:1) and purple (`#a77bff`, was 4.18:1) now pass WCAG AA, and a 9 px muted strategy chip became 11 px primary text. axe-core reports 0 contrast failures on LIVE and Settings.
- **M12: the companion orb respects reduced motion**, including the SVG `<animateMotion>` icon that CSS cannot stop, and the page leaves room below the last card so the orb never covers it for good.
- **L3: Total Balance shows $100.00 for a $100 start.** The tile summed each pair's display-rounded equity (3 x $33.33). State now carries `books_equity_usd`, the books total rounded once, and the dashboard prefers it.
- **L4: one number format.** Prices have thousands separators from $1 up (ETH read `$1890.00`), and indicators show 2 decimals from 1 up and 4 below, never 6.
- **L5: a SELL on a flat spot book reads "NO POSITION"** in muted grey with an explanation, instead of a red SELL every tick.
- **L6: the loader tells the truth.** The fake percentage is gone, replaced by an indeterminate bar. The status line names the URL it is waiting on and, when the agent refused the dashboard, the reason and the fix (a console-only "WS auth rejected" before).
- **L8: plain-language tooltips** for the strategy-gate verdicts (`FIDELITY_FAIL`, `INSUFFICIENT_DATA`) and the S3 states (`none`, `degraded`), pointing to `docs/TRADE_PLAN.md` and the S3 results.

### Fixed: first run and Lab

- **M7: paper and live check kraken-cli at boot.** Without it they ground through about 50 s of failing calls and then idled past `--duration`. `KrakenCLI.preflight` runs `kraken --version` (retried once for a cold WSL start). A missing CLI exits 2 with the fix: install the pinned version, set `HYDRA_WSL_DISTRO`, or use `--demo`. Presence is the exit status, so a CLI that runs but prints an unfamiliar version only warns, and so does any version other than the 0.4.1 pin: refusing would stop exits after an upgrade.
- **L1: the footer shows the kraken-cli the agent found** (`state.kraken_cli`), "not used (demo)" in demo, and the pin beside a different version. It was hardcoded to v0.4.1. The boot banner reuses the preflight result instead of printing `vunknown`.
- **M6: demo opens on LIVE with no key banner.** The login ack carries `engine_mode`; a demo session also drops a key status left in storage by an earlier live sign-in.
- **M4: nudge prompts stay out of the chat.** The scheduler's "system: volunteer a brief proactive market observation" was journaled as a user turn and replayed in the transcript. It is journaled under a hidden role, still replayed to the model as the user turn it answered, and transcripts written before the fix hide those lines by prefix.
- **M8: Lab sliders reach every valid value.** The step is a power of ten near 1/100 of the range (`lab_slider_step`): the ATR and Bollinger multipliers step 0.01 instead of 1.0, so the live 1.8 is reachable again.
- **M9: a refused Lab request clears RUNNING / IN FLIGHT**, and Run is disabled, with a hint, when the store has no 1h bars for the pair.
- **L9: the Lab lists the pairs this agent runs**, not a hardcoded list with the retired SOL triangle.
- **L10: the flywheel report names its own research universe** (BTC/USD, SOL/USD with SOL staking carry) as independent of the agent's pairs. The universe is unchanged: its saved ledger and evidence are built on it.
- **L11: `hydra_walk_forward.py`, `hydra_tuner.py` and `hydra_backtest_tool.py` answer `--help`** and write nothing. The tool smoke test used to ignore the flag.
- **L12: the quick-start backtest prints Sharpe only from 30 trades.** It printed `sharpe=5.25` from one trade. The metric itself is unchanged.
- **M13: the production watchdogs wait while :8765 is busy**, with backoff and the holder's PID, instead of exiting for good and leaving the agent down.
- **M5 (partial): the companion no longer answers with a raw exception.** With no LLM key it replied `(unable to reach xai: RuntimeError: XAI_API_KEY not set)`. It now names the missing key, says where it goes, and that trading does not need it; other provider failures read "couldn't reach … try again". Provider keys in setup and Settings, routing with fallback and the AI chip remain v2.37 work.
- **L15:** `.env.example` documents `HYDRA_ENCRYPTION_KEY` and how to generate one. (`HYDRA_RELEVANT_PAIRS` and `HYDRA_ROOT`, also flagged, are Python constants, not env flags.)

### Not reproduced

- **L14:** `heartbeat/tests/test_ws.py` is not in this checkout, and `ruff format --check .` is clean (291 files).

---

Older releases: [GitHub Releases](https://github.com/eternal-roman/hydra/releases), or `git log -p CHANGELOG.md`.
