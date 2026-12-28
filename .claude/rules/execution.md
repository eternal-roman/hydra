---
paths:
  - "hydra_agent.py"
  - "hydra_engine.py"
  - "hydra_quant_rules.py"
  - "hydra_streams.py"
  - "hydra_kraken_cli.py"
  - "hydra_brain.py"
  - "hydra_pair_registry.py"
  - "hydra_config.py"
  - "hydra_rm_features.py"
  - "hydra_derivatives_stream.py"
  - "hydra_companions/**"
  - "tests/**"
---

# Execution-path rules (HIGH severity if violated)

Each line is the rule, then the mechanism or the failure behind it.

**Trend decisions**
- **The daily trend is the only thing that opens, resizes or closes a warm
  pair.** Its reasons start with `TREND:`. `execute_signal` refuses any other
  signal on such a pair, and `_route_phase2` sends it past the AI, R1–R11 and
  the coordinator (`state["decision_layer"] = "daily_trend"`).
- **Only completed UTC days count** (`daily_closes`). The forming
  day used to flip a decision and flip it back.
- **Not warm means no entries, and every exit.** `intraday_entries=False` on
  live engines keeps hourly signals from opening.
- **Daily closes come from Kraken's 1440m bars** at boot and once per UTC day,
  retried every tick (`_refresh_daily_closes`). Streamed candles alone left a
  wrong or missing close when the computer slept across midnight.
- **`_trend_sized_day` moves only when a re-size fills.** A rolled back or
  partial one is still owed.
- **`is_protected_flatten_reason`** covers `hold_through:force_flatten`,
  `trend:exit` and `trend:trim`: no rule, veto or zero multiplier stops them.

**Drawdown and exits**
- **No halt.** `current_drawdown_pct` and `max_drawdown` are records. Snapshots
  from older versions may hold `halted`; it is ignored.
- **Drawdown is measured on Hydra's own books** (`_books_equity_usd`), not on
  the Kraken account. Every write of engine cash that is not a fill goes
  through `_reseed_engine_cash`, which rescales the peak, so moving capital
  never looks like a gain or a loss. An unpriced position skips the tick.
- **A running agent books only a flow Kraken labels** (`_apply_cash_flows`, the
  balance stream's `category`). A balance difference may be a fill in flight.
  It waits for `PLACED` rows, whose rollback would undo it.
- **Entry controls never gate exits.** `tradable=False` comes from the quote
  balance, which a sell does not spend. Gating exits on it stranded coins.
- **An exit or a crash leaves resting orders on the book.** There is no
  exchange-side timer. `_place_order` writes the rolling journal before it
  sends and again on the reply, so a restart always finds the order.
  Do not save the snapshot there: another pair may hold an unplaced trade.

**Rules and the AI (trend switched off only)**
- **R1–R11 run without the AI.** `_apply_quant_guardrails` runs when
  `self.brain` is None.
- **The AI may veto or exit, never open.** Fresh and cached verdicts go through
  `merge_llm_verdict`. A call that outlasts the tick is abandoned and writes
  nothing.
- **Nothing in the brain's tool loop runs inline.** It is on the live tick
  thread; long work goes through `BacktestWorkerPool`.
- **QFE (R11) only lets an existing SELL through**, at `QFE_MIN_PROFIT_PCT` or
  more and with no squeeze. It never opens.
- **Always `tick(generate_only=True)`, then execute** after the coordinator.

**Sizing and balances**
- **Gross and free balance differ.** Equity reads gross; spending reads free
  through `_get_real_quote_balance`. Sizing on gross commits held money twice.
  A failed free read falls back to gross; a successful zero is zero.
- **Pools are per quote.** Live engines sharing a quote split it. On resume, a
  book with a position or a `PLACED` row keeps its cash, and so does a restored
  flat book; new pairs share the surplus. An equal re-split moved gains between
  engines at every restart.
- **The position cap binds last**, on gross inventory, after any multiplier. A
  floor added after a multiplier must scale by it.
- **Unknown bases are never sized** or written off at a made-up minimum.

**Orders and the journal**
- **One resting order per pair.** A second one makes the first one's fill
  restore an older snapshot. An opposite signal cancels the resting order and
  places nothing that tick.
- **An ambiguous placement stays `PLACED`** with `lifecycle.unconfirmed`,
  tracked by `userref`. The stream names it, or after
  `UNCONFIRMED_PLACEMENT_GRACE_S` Kraken is asked (`KrakenCLI.find_order`).
  Only Kraken's answer that it has no such order rejects the row. A silent
  stream proves nothing: kraken-cli reconnects by itself, so it looks healthy
  offline, and trusting it bought twice.
- **A left-behind order is re-priced** (`_reprice_stale_resting`): older than
  `HYDRA_ORDER_REPRICE_S` and `HYDRA_ORDER_REPRICE_BPS` from the touch.
- **Fills replay.** A terminal fill restores `pre_trade_snapshot` and replays
  at `avg_fill_price`, also for a previous session's orders.
- **`PLACEMENT_FAILED` rows never reach disk.** `_journal_for_persistence` is
  the only way out. `_trim_journal` never drops a `PLACED` row.
- **Snapshot when the book changes**, even if the journal did not grow.

**Ticks and streams**
- **Every pair with a state lands in `all_states`**, outside the brain
  branches. Nesting it dropped exits while everything looked healthy.
- **Stream recovery runs in `finally`.** A skipped pair is `None`: use
  `.get(pair) or {}`.
- **Finished bars arrive in final form** (`latest_closed_candle` before the
  forming bar). With no pushed candle a pair ticks from `kraken ohlc`.
- **`STDOUT_HEARTBEAT_REQUIRED = False`** on the execution and balance streams:
  kraken-cli 0.4.1 prints no heartbeat there.
- **`hydra_rm_features.py` is pure**: no I/O, `None` when data is short.

**Pairs**
- **`PairRegistry` owns names and minimums.** Never write another alias table.
  A pair with missing metadata is skipped loudly, never given a default.
- **Coordinator code uses roles** (`stable_sol`, `stable_btc`, `bridge`), not
  pair names. The bridge is `exit_only` unless `HYDRA_BRIDGE_TRADING=1`.
- **Resume remaps the same base between stable quotes** and never flips quotes
  for the whole book. An interval change drops hourly candles only.
