# Companions

Chat assistants in the dashboard (Athena, Apex, Broski). They read the agent's
state, explain it, and can propose trades that the user confirms. Code is in
`hydra_companions/`; personas are the JSON files in `souls/`.

**Kill switch:** `HYDRA_COMPANION_DISABLED=1`. Other flags are in
[REFERENCE.md](REFERENCE.md#env-flags-kill-switches-and-opt-ins).

## Safety

1. A companion cannot place, cancel or change an order. No such tool exists.
   Execution starts only when the user clicks Confirm.
2. Confirmed trades are **paper** unless `HYDRA_COMPANION_LIVE_EXECUTION=1`.
3. Each proposal carries an HMAC token and expires after 60 seconds.
4. At most 5 tool calls a turn; results are capped at 8 KB.

A proposal is rejected (`ProposalValidator`) when:

- it has no stop-loss, or it is a market order;
- its pair is not one the agent trades;
- it is under the exchange's `ordermin` or `costmin`;
- account equity is unknown;
- its value exceeds the engine's position cap;
- Kraken is in `maintenance` or `cancel_only`;
- it breaks a cap below.

Values live in `hydra_companions/model_routing.json` → `safety_caps` (that file's `comment` field is the authority on enforcement status). **Enforced** = a code path rejects the proposal; **declared** = the number exists in JSON but nothing reads it.

| Cap | Athena | Apex | Broski | Status |
|---|---|---|---|---|
| Max trades / day | 4 | 6 | **9** | Enforced — `coordinator.confirm_trade` + `live_executor`, live-execution path only |
| Max risk / trade (% equity) | 0.5% default / 1.0% ceiling | 1.0% | **1.5%** | Enforced — `ProposalValidator.validate_trade` |
| Price-band from mid (hard) | ±3% | ±4% | **±6%** | Enforced — `ProposalValidator.validate_trade` |
| Max ladder rungs | 4 | 4 | **5** | Enforced — `ProposalValidator.validate_ladder` |
| Daily chat budget (USD) | $2 | $3 | $2 | Enforced — `CompanionCoordinator` cost counter |
| Max concurrent risk (% equity) | 2.0% | 3.0% | **4.5%** | **Declared only** — no code reads this key |
| VOLATILE regime | blocked or half-size | half-size | half-size allowed | **Declared only** — no code reads `volatile_regime_policy`; the soul's `avoided_regimes` reaches the prompt, which is persuasion, not a gate |

## From confirm to order

Token check, validator, Kraken status, daily trade count, journal row, then a
post-only order with a `userref` that names the companion. The normal
execution stream handles fills. All ladder rungs are placed at once; if price
crosses the ladder's invalidation level, unfilled rungs are cancelled.

## Tools

| Tool | Type | Available to |
|---|---|---|
| `get_live_state()` | read | all |
| `get_pair_metrics(pair)` | read | all |
| `get_positions()` | read | all |
| `get_balance()` | read | all |
| `get_recent_trades(n)` | read | all |
| `get_brain_outputs(pair)` | read | all (read-only view of analyst/risk outputs for this candle) |
| `simulate_trade(pair, side, size, limit_price)` | read (pure) | all |
| `propose_trade(pair, side, size, limit_price, stop_loss, rationale)` | proposal | all |
| `propose_ladder(pair, side, total_size, rungs[], stop_loss, invalidation_price, rationale)` | proposal | all |
| `recall_memory(topic)` | read | all (own memory only) |
| `remember(topic, fact)` | write | all (own memory only) |

| Tool | Purpose |
|---|---|
| `get_order_journal(pair?, side?, strategy?, state?, since_iso?, limit=50)` | Full journal read with filters. Memory-first (broadcast snapshot tail), disk-fallback (`hydra_order_journal.json`). **Always returns ascending by `placed_at`** — matches Apex's chronological-before-indictment protocol. Limit capped at 200 with `truncated: bool` flag. |
| `get_chart_snapshot(pair)` | Ultra-tight structural fingerprint — regime, strategy, last signal, RSI / ATR% / BB position, BB touch recency, ATR expansion ratio vs median. No raw OHLCV. |
| `get_chart_summary(pair, lookback_n=50)` | Richer timeframe metrics — swing H/L, realized range, RSI range, ATR% median + current, BB touch counts, directional bias (linear fit slope). Lookback capped at 200. No raw OHLCV. |

Each persona's `capabilities.tool_access` lists what it may call. A persona
without that block has no tools.

## Personas

`compiler.py` turns a persona file into a system prompt. Beyond the basic
blocks (identity, voice, values, rules, trading philosophy):

| Section | Compiled? | Purpose | Shape |
|---|---|---|---|
| `intellectual_lineage` | ✓ `## Where my rules come from` | Mentors / authors / sources with what was taken and what was rejected | Array of CBP entity nodes: `{id, type:"entity", val:{author,key_work,chapter_or_concept,what_*_took,what_*_rejected}, w, decay, tags}` |
| `formative_incidents` | ✓ `## How I got here` (top 3 by `w`) | Dated, weighted narratives with explicit lessons | Array of CBP state nodes: `{id, type:"state", val:{date,title,narrative,lesson}, w, decay, tags}` |
| `beliefs` | **No** — read into a local, never rendered | Weighted, decay-tagged held convictions | Array of CBP state nodes: `{id, type:"state", val:"<statement>", w, decay, decay_trigger?, tags}` |
| `past_selves` | **No** — read into a local, never rendered | Prior versions of the persona linked via `supersedes` edges | Array of CBP entity nodes |
| `provenance_edges` | **No** — the compiler never reads this key | Typed, directional, optionally conditional edges connecting rules → incidents → mentors | Array of CBP edges using the standard-8 vocab (`causes, correlates, contradicts, qualifies, supersedes, requires, inhibits, amplifies`) with `strength ∈ [-1,1]` and `conditional` expressions |
| `conditional_rules` | ✓ `## Gated rules` | Behavioral rules with CBP `conditional` activation expressions | Array of `{base_rule_id, condition_label, conditional, modified_template, note?, invokes_protocol?}` |
| `fallibility` | ✓ `## Known fallibilities` | Self-correction protocol for known biases | `{stance, known_biases[], self_correction_protocol:{id, title, triggered_when, protocol, recovery_phrase}}` |
| `non_trading_interests` | ✓ `## Human texture` | Interests that bear on the companion's thinking | Array of `{interest, depth, bears_on_trading}` |
| `internal_tensions` | ✓ `## Human texture` | Honest tradeoffs / costs of the persona | Array of `{tension, cost, honest_acknowledgment}` |
| `capabilities` | ✓ as `CompiledSoul.tool_access` (allowlist, not prose) | Per-soul tool allowlist | `{tool_access:[], tool_access_note?, preferred_intents_for_tool_use:[]}` |
| `voice.modes` | ✓ `## Voice modes` | Multi-mode voice register with switching rules | `{default_mode_id, modes_available:[{id,when,register,median_words,capitalization,example}], switching_rules:[]}` |

Sections marked **No** change nothing until `compile_soul()` reads them.

## Memory

Per companion and per user; one companion never sees another's.

- `.hydra-companions/transcripts/`: every turn. The last 20 are sent.
- `.hydra-companions/memory/`: facts the companion chose to keep, up to 4 KB,
  least recently used dropped first.

Nudges (`HYDRA_COMPANION_NUDGES=1`) are off by default: at most one in ten
minutes, and none while the user is active.

## WebSocket messages

**Client → server:**
- `companion.connect { user_id, companion_id, last_seen_message_id? }`
- `companion.message { companion_id, text, context_snapshot_id? }`
- `companion.switch { from_id, to_id }`
- `companion.trade.confirm { proposal_id, confirmation_token }`
- `companion.trade.reject { proposal_id }`
- `companion.ladder.confirm { proposal_id, confirmation_token }`
- `companion.ladder.reject { proposal_id }`
- `companion.ladder.modify { proposal_id, rung_updates: [...] }`
- `companion.memory.forget { companion_id, topic }`

**Server → client:**
- `companion.hello { companion_id, mood, history_tail, unread }`
- `companion.message.delta { id, companion_id, text_delta }` (streaming)
- `companion.message.complete { id, tool_calls_made, model_used }`
- `companion.trade.proposal { proposal_id, card, confirmation_token, ttl_expires_at }`
- `companion.ladder.proposal { proposal_id, card, confirmation_token, ttl_expires_at }`
- `companion.trade.executed { proposal_id, journal_entry_id }`
- `companion.trade.failed { proposal_id, reason }`
- `companion.mood.change { companion_id, mood }`
- `companion.typing { companion_id, state }`
- `companion.cost_alert { companion_id, daily_cost_usd, threshold_usd, action }`
- `companion.system_note { text }` (rare — for degradation notices, e.g. fallback model used)
