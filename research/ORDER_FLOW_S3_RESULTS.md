# Order-flow heartbeat and S3 bounce results

Current results for two studies. Neither one places an order.

This file used to be `heartbeat/HONEST_FINDINGS.md`. The methods and the
per-trade story for S3 are in `research/S3_BOUNCE_EDGE_2026.md`. The
2026-10-02 heartbeat rescore is in
`research/HEARTBEAT_FUNNEL_2026-10-02.md`.

Numbers below are rounded to two decimals. The cited file has the full
precision. A result that was later withdrawn stays in the record and is
marked withdrawn.

## Current verdicts

| Study | Result | Orders |
|---|---|---|
| Heartbeat P(up), bounce+3 | Fail. The 2026-07 pass is withdrawn. Leak-fixed mean AUC is 0.38 / 0.63 / 0.42 / 0.38 (BTC / ETH / SOL / ZEC). The promote bar is 0.70. | No. Display, shadow co-log, and brain advisory only. |
| S3 daily bounce, exit X1 | Point estimate is positive. It is not significant. BTC t = 0.74, ETH t = 1.59, pooled t = 1.74. | No. Shadow only (`HYDRA_S3_STRATEGY`). |
| ZEC | Flow fail. S3 excluded (classifier fail, worst loss geometry). | No. |

## Heartbeat order flow

Question: after a bounce, does the order-flow posterior separate reversals
from fakes by the third ATR extension (bounce+3)?

The promote bar is `auc_promote: 0.70` in `heartbeat/config/default.yaml`.
One fold above 0.70 is not a pass. The mean across the walk-forward folds
has to clear the bar.

### Leak-fixed rescore (2026-10-02)

This is the result to use.

The July scorer also scored checkpoints at or after the candle that
resolved the event. With that leak, null tapes reach AUC about 0.60.
`labeler.p_at` and `calibrate.event_vectors` now stop at `resolve_idx`
(`heartbeat/tests/test_labeler.py`). The rescore uses the stored Kraken
tape, tiers 0 and 1, and does not write weights.

Source: `research/data/abi/heartbeat_leakfix_2026-10-02.json`.

About half of the events are already resolved by bounce+3, so they are
not scored. Only folds 3 and 4 have enough training events. Test folds
are 7 to 11 events.

| Pair | Events | Scored at bounce+3 | Tier 0 mean AUC | Tier 0+1 mean AUC | Tier 0 fold AUCs (n) |
|---|---|---|---|---|---|
| BTC/USD | 69 | 35 (16 reversal / 19 fake) | 0.38 | 0.38 | 0.10 (7), 0.67 (7) |
| ETH/USD | 77 | 39 (17 / 22) | 0.63 | 0.55 | 0.67 (7), 0.60 (11) |
| SOL/USD | 80 | 43 (19 / 24) | 0.42 | 0.67 | 0.73 (8), 0.11 (11) |
| ZEC/USD | 75 | 46 (20 / 26) | 0.38 | 0.38 | 0.50 (9), 0.25 (10) |

Nothing clears 0.70. SOL's tier 0+1 mean of 0.67 is one fold at 0.87
(n = 8) and one at 0.46 (n = 11), with 10 features fit on about 20
training events. Tier 1 stays off. The confirmer role is unproven.

Uncalibrated scores are not a signal. On the July BTC report the
uncalibrated AUC is about 0.55, and the top bin is not calibrated
(`heartbeat/evidence/real_tape/eval_BTC_USD_1h.md`).

### July 2026 run (withdrawn)

90 days of Kraken trades, walk-forward, train strictly before test.
These means included resolved checkpoints. Do not quote them as the
current pass.

| Pair | Events | Fold AUCs at bounce+3 | Mean | Recorded then |
|---|---|---|---|---|
| BTC/USD | 69 | 0.90, 0.55, 0.84 | 0.76 | Pass, withdrawn |
| ETH/USD | 77 | 0.73, 0.77, 0.69 | 0.73 | Pass, withdrawn |
| SOL/USD | 80 | 0.62, 0.65, 0.40 | 0.56 | Fail |
| ZEC/USD | 75 | 0.61, 0.76, 0.46 | 0.61 | Fail |

Reports: `heartbeat/evidence/real_tape/`. ZEC's paper-sim gain in that
window was the market, not the signal: the inverse control was +24.6%
(`heartbeat/evidence/paper_bounce_sim_ZEC.json`).

### What the heartbeat code checks

These are implementation checks, not a claim of edge.

- No lookahead: incremental state matches a prefix replay.
- Determinism: replays share a SHA-256 (gate2 reports).
- Fitted weights are the weights the live posterior uses.
- A reconnect or a bad backfill taints the event, and tainted events
  stay out of the eval.
- The 1h store was healed from trades (2159 of 2159 hours). Refresh
  skips the forming candle.

Still open, and not a promote: a 24 hour live socket soak, and a
socket-kill drill. Both are mock-tested only.

## S3 daily bounce

Exit X1 is a close-fill stop: level 0, target 3.3 ATR, 200-bar horizon.
The shadow window is still the authority on whether that exit holds up
out of sample. Setting `HYDRA_S3_STRATEGY=1` logs arms. It does not send
orders. There is no `HYDRA_S3_LIVE` path.

### Exit and classifier gates

| Gate | Verdict | Evidence |
|---|---|---|
| Daily 6-feature logistic, train-p75 gate | Pass on BTC and ETH. Fail on ZEC. | `heartbeat/evidence/bakeoffs/s3_daily_classifier.json` |
| Use heartbeat to gate Hydra entries | Inconclusive. The v2.28 window had zero BUYs, so a confirmation gate had nothing to confirm. | `heartbeat/evidence/hydra_bakeoff.json` |
| Exit policy X0 / X1 / X2 / X3 / T_K | Adopt X1 (+2.36 vs +1.72 percent per trade pooled). Kill flip and hybrid. The flip's +13.2 percent per trade sat in one fold, and its median hold was one bar. | `heartbeat/evidence/bakeoffs/s3_exit_policy.json` |
| Fixed hold of K bars, K from 1 to 60 | A hold that wins every time is refuted. Hit rates include 0.50 in the interval on every asset. Long holds are lottery-shaped (ETH K=50 mean +13.1 percent, median −4.1 percent). ETH K=60 has a positive bootstrap lower bound and is a shadow arm only. | `research/data/s3/s3_hold_horizon.json` |
| Trail exits X4a and X5 | No change of basis. X4a passed the first checks and failed leave-one-year-out (one ETH 2019 fold carries it). X5 did not beat its control. Both stay shadow arms. | `heartbeat/evidence/bakeoffs/s3_trail_exit.json` |

### Per-asset X1 result

Recomputed from `research/data/s3/s3_trade_ledger_x1.json` (69 trades,
one-sample t on `ret`, sample standard deviation). A positive-return
share is the fraction of those trades with `ret > 0`.

| Subset | Trades | Mean per trade | Positive-return share | t |
|---|---|---|---|---|
| BTC/USD | 23 | +1.17% | 0.696 | 0.74 |
| ETH/USD | 27 | +3.28% | 0.630 | 1.59 |
| ZEC/USD | 19 | +1.22% | 0.684 | 0.42 |
| BTC+ETH | 50 | +2.31% | — | 1.74 |

A 5,000-draw bootstrap of the trade mean (seed 7) gives 95% intervals
BTC [−1.99, +4.10], ETH [−0.70, +7.23], and BTC+ETH [−0.21, +4.86].
Each interval includes zero. An earlier note listed ETH at +3.34% per
trade and a 0.643 win rate. Those two figures are not in this ledger.

ZEC stays out. The classifier failed, the loss geometry was the worst
of the three (−13.9% average loss), and the trail failed there. ZEC
bars can still feed a breadth feature.

Every stop in the studied set was a loss. The stop is insurance, not a
source of edge. About 40% of stops were whipsaws, and no tested
entry-time feature predicted which ones. The supported description is a
short-horizon bounce (win rate about 0.63 to 0.70) with a bounded tail,
not a claim that winners should be held.

Six overlapping trades on the committed Kraken daily fixtures match the
ledger: each forward return is the price change minus 0.52% (26 bps a
side).

### Closed lines

Do not reopen these without a new anomaly. Evidence is under
`research/data/s3/killed/` and in
`heartbeat/evidence/abi/s3_trail_funnel_2026-07-19.md`.

Freshness gate, close-confirm exits, the 1h envelope, flip and hybrid
exits, a blind K-bar hold, the 1h bounce family, regime-priced stops,
a winner's-curse margin, shock annealing, an MA200 front gate, and
time-stops.

Two ideas are watched and underpowered, not promoted: post-stop
re-entry (n = 7) and a breadth-horizon inversion.

### Still required before any order

- The shadow window has to finish. It is the check on the provisional
  X1 result.
- A confirmer bakeoff (`s3_heartbeat_confirmer`) has to pass before
  heartbeat can skip an S3 buy. The engine book had 0 BUYs in 365 days
  under the rails, so that bakeoff does not have the trades it asked for.
- Trail arms, a daily entry with a 1h exit, and a live S3 order path
  stay off.

## Other decisions recorded in the same 2026-10 pass

These are not heartbeat or S3 results. The write-up is
`research/ABI_FUNNEL_2026-10-01.md`.

- The older trend-gate files (`trend_overlay_gate.json`,
  `trend_entry_gate.json`, `conviction_sizing_gate.json`) predate the
  fill, fee, and walk-forward fixes, and they have at most 11 round
  trips in a 3-year window.
- `trend_results.json` pays 4% on idle cash and is not a clean timing
  result. An independent monthly replication finds no Sharpe gain from
  timing, only a smaller drawdown
  (`research/data/abi/trend_independent_killtest.json`).
- Vol targeting is most of the daily-trend difference. SMA10 timing
  with a vol target has Sharpe 1.052 and max drawdown 33.0%. A
  vol-targeted buy-and-hold has 0.979 and 50.1%. Buy-and-hold has
  0.822 and 79.2%
  (`research/data/abi/trend_voltarget_monthly_killtest.json`). That
  comparison meets the pre-registered sleeve checks and is not
  significant (bootstrap range [−0.13, +0.37]). The engine gate
  `tools/trend_sleeve_gate.py` is what decides whether a pair trades
  the sleeve. Registration:
  `research/data/trend_sleeve_REGISTRATION.md`.
- Killed in that cycle: a quantum-kernel next-bar classifier, treating
  1h post-only fills as a winner's curse (a SELL filled inside one bar
  0.94 of the time), and trend timing as a Sharpe improvement.
