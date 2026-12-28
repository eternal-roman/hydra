# Trade plan

Hydra holds a coin while its daily trend is up and holds cash while it is not.
The measurements behind each rule, and their limits, are in
[research/EVIDENCE.md](../research/EVIDENCE.md).

| Rule | Value |
|---|---|
| Pairs | BTC/USD and ETH/USD, one independent book each. `--pairs auto` adds other held coins, not ZEC |
| Clock | Once a day, on completed UTC daily closes. The day in progress never counts |
| Score | `0.4·[close > SMA200] + 0.4·[EMA20 > EMA100] + 0.2·[above the 55-day high, until below the 20-day low]` |
| Enter | Score ≥ 0.6 and no position |
| Exit | Score < 0.6. Sells everything |
| Size | Equity × position cap × `clamp(30 / realised volatility, 0.2, 1)`, volatility over 21 days |
| Position cap | 40% (30% in conservative mode), or 10–95% in Settings. This is the risk dial |
| Re-size | Every 30 days, when the position is more than 10% off target. Trims winners, tops up losers |
| Deposits and withdrawals | Counted while running and at start. They change the next entry or re-size and send no order themselves |
| Orders | Limit post-only at the touch, re-priced when the market leaves (`HYDRA_ORDER_REPRICE_*`) |
| History needed | 210 completed days. Until then a pair does not enter; it can always exit |

**What cannot change a trend decision:** the AI, the R1–R11 rules, the
cross-pair coordinator, hourly signals, and confidence. None improved results.
They still apply to a pair with the daily trend switched off
(`HYDRA_TREND_OVERLAY=0`), which returns that pair to the hourly engine. That
engine has no measured edge.

**There is no drawdown kill switch.** Drawdown is measured and shown. The size
cap, volatility scaling and the trend exit control the risk.

**Expect** a few trades per pair a year, positions held for weeks or months,
more small losses than wins, and flat or negative years.

## Each week

1. Streams are healthy on the dashboard, and no order has rested past the
   re-price window without a reason.
2. The Trade plan panel matches the position: it shows the price that flips
   the next decision.
3. `python -m tools.strategy_lab review` compares what fills cost with the
   50 bps a side assumed in the evidence.

## Changing the plan

Add the idea to `tools/strategy_lab.py` and run `test`. It must beat the live
rule on coins it was not designed on. The result is recorded either way, and
an idea that failed is not run twice.
