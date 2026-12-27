---
paths:
  - "hydra_backtest*.py"
  - "hydra_walk_forward.py"
  - "hydra_experiments.py"
  - "tools/**"
  - "research/**"
  - "heartbeat/**"
---

# Backtest and evidence rules (HIGH severity if violated)

- **Candles align on timestamp, never on index.** `BacktestRunner._loop`
  advances only the pairs whose next bar is earliest. Real stores have gaps;
  zipping by index skews every pair after the first one.
- **No lookahead.** Decide on completed bars and fill on a later one.
  `tools/strategy_lab.py` cuts the future off to check each idea.
- **Judge on unseen data.** Write the pass criteria down before reading the
  held-out coins, include the opposite of the idea as a control, and record
  the result in `research/ledger.json` either way.
- **Bootstrap in circular blocks**, at most round(n^(1/3)) trades long. A
  non-circular block of 20 called 26% of zero-edge series significant; the
  nominal rate is 2.5% and this one measures about 3.4%.
- **A per-trade Sharpe scales by √(trades a year)**, not √(bars a year). The
  wrong one is about 93 times too large on hourly bars.
- **Synthetic bars test machinery, not markets.** They start at
  `SYNTHETIC_EPOCH_S`, never at the wall clock.
