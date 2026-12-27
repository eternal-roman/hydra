# heartbeat: order-flow P(up)

A posterior probability that the current candle closes up, updated on every
trade from its price, size and aggressor side. Works on any tape that carries
the aggressor side; OHLCV alone is refused.

**It has no measured value for trading.** After a label leak was fixed, its
walk-forward missed the 0.70 AUC bar on BTC, ETH, SOL and ZEC, and the best
decile of order flow earns less than fees
([EVIDENCE.md](../research/EVIDENCE.md)). Hydra shows it and never trades on it.

## Install

```bash
pip install -e ./heartbeat          # from the Hydra checkout; add [dev] for tests
heartbeat run-dataset heartbeat/tests/fixtures/sample_trades.csv --symbol AAPL --tf 1h --json
```

Distribution `heartbeat-flow`, import `heartbeat`, Python 3.11+.

## CLI

```bash
heartbeat run-dataset PATH --symbol AAPL --tf 1h [--weights PATH] [--json]
heartbeat backfill --pair BTC/USD --tf 1h --days 90     # historical tape via REST Trades
heartbeat run --pair BTC/USD --tf 1h                    # live WS stream + P(up) per heartbeat
heartbeat eval --pair BTC/USD --tf 1h                   # labeler + metrics -> report
heartbeat calibrate --pairs BTC/USD,ETH/USD --tf 1h --walk-forward
heartbeat replay --tape data/BTC_USD/1h/tape/part-....parquet
heartbeat status                                        # feed health + current P(up)
heartbeat synth --pair BTC/USD --tf 1h --days 150 --seed 7
```

## Estimator

```
S_i(t) = λ_hb · S_i(t−1) + z_i(t) / h        (per-feature evidence sum)
L(t)   = Σ_i w_i · S_i(t)                     P(up) = σ(L)
```

* `λ_candle = 1 − 1/N` (N = 30 candles); `λ_hb = λ_candle^(1/h)` where
  `h` = rolling median heartbeats-per-candle, frozen at candle open —
  memory is defined in candle units, not tick units.
* The `1/h` evidence scaling makes the candle-close-sampled recursion
  match the candle-level recursion `L ← λ·L + w·z` regardless of trade
  rate (asserted by `test_candle_unit_memory`).
* `z_i` = raw feature value robust-scaled to ~[−1, 1] (median/MAD over
  trailing 500 candle closes, frozen at candle open, persisted).
* Because `L = Σ w_i S_i` **exactly**, a no-intercept L2 logistic
  regression on snapshot `S` vectors fits the live posterior in its true
  functional form — calibrated weights drop into `features.weights` with
  zero approximation gap.

Features live in `src/heartbeat/features/`. Tier 0 is on; tiers 1 and 2 are
off (`features.enabled_tiers`).

## Reading the output

`heartbeat run` writes `data/heartbeat_status_<PAIR>.json` atomically and
answers one JSON line per line sent to `127.0.0.1:8790`:

```json
{"pair": "BTC/USD", "tf": "1h", "p_up": 0.6421, "L": 0.5843,
 "ts": 1752741032.417, "candle_progress": 0.47, "tainted": false,
 "gap_count": 0, "max_clock_skew_s": 0.213, "alerts": 0,
 "features": {"clv": {"z": 0.4, "raw": 0.7}, "ofi": {"z": 0.1, "raw": 0.05}}}
```

- `tainted: true`, or a `ts` older than 300 s, means no opinion. It never
  means 0.5.
- Without a weights file for the pair the status is `degraded` and `p_up` is
  close to a coin flip. Weights are looked up in `data/reports/`,
  `evidence/real_tape/`, then the store root.
- Trades come only from exchange timestamps. A gap that cannot be backfilled
  taints every candle it touches, and tainted candles are left out of scoring.
- The same tape and config give the same digest on one platform; `math.exp`
  differs between platforms.

## From code or an agent

```python
from heartbeat import run_dataset, call_tool, TOOL_SCHEMAS

run_dataset("tape.csv", symbol="AAPL", tf="1h").p_up
call_tool("heartbeat_run_dataset", {"path": "tape.csv"})   # never raises
```

Tools: `heartbeat_requirements` (columns a tape needs), `heartbeat_run_dataset`
(give exactly one of `path` or `rows`), `heartbeat_explain`. The reply is
`{"ok": true, "result": ...}` or `{"ok": false, "error": {"code", "message",
"hint"}}` with code `missing_dataset`, `invalid_dataset`,
`invalid_arguments`, `unknown_tool` or `tool_error`.
