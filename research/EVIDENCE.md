# Evidence

What was measured, how, and what it does not prove. Every number is net of
costs. New ideas go through `python -m tools.strategy_lab`; verdicts are in
[ledger.json](ledger.json).

**Tape:** Binance spot bars, 2017-08 to 2026-11. Kraken and Binance daily
returns correlate at 0.9998 (median price gap 4 bps).
**Cost:** 50 bps a side: Kraken Pro tier 1 maker fee of 40 bps (since
2026-07-09) plus 10 bps slippage.

## What Hydra trades: the daily trend

The rule was designed on BTC and ETH. The pass criteria were written down
before the seven other coins (SOL, XRP, LTC, ADA, LINK, BNB, DOGE) were read.
All six passed. At the default 40% cap:

| Seven unseen coins, equal weight | Yearly return | Sharpe | Worst drop |
|---|---:|---:|---:|
| Daily trend | 8.9% | 0.99 | 13.1% |
| Always in, same sizing | 11.7% | 0.86 | 22.3% |
| Opposite of the trend | 0.2% | | |
| Trend, with the old hourly exits | 0.7% | | |

- All seven coins made money.
- 95% bootstrap range for the yearly mean: 1.9% to 16.6% with 20-day blocks,
  0.6% to 19.2% with 120-day blocks, which suit positions held for months.
- By year, 2018 to 2026: −3, 6, 20, 42, −3, 5, 21, −4, −1%.
- BTC and ETH together: 8.4% a year, Sharpe 0.87, worst drop 12.2%.
- The shipped engine, replayed on this tape through `BacktestRunner`, matches
  the simulator. `tools/strategy_lab.py` is a separate implementation and
  gives 9.0%, 1.01 and 13.1%.

**Coins that died.** Every coin above still trades, which flatters the rule.
So it was run, unchanged, on every other Binance coin listed before 2022 with
575 days of bars, each to its last bar: 286 coins, 130 of them since dropped.
Stablecoins, wrapped and leveraged tokens are left out.

| Equal weight | Yearly return | Sharpe | Worst drop |
|---|---:|---:|---:|
| Daily trend, all 286 | 4.3% | 0.72 | 10.7% |
| Always in, all 286 | 4.2% | 0.43 | 25.1% |
| Daily trend, the 130 dropped | 4.5% | 0.72 | 10.7% |
| Always in, the 130 dropped | −0.2% | 0.04 | 49.7% |

The rule protects, and survivorship did not create that. The return on a coin
picked at random is about half of what the seven survivors showed, and 64% of
coins made money.

**What this is not.** It earns less than holding at the same size and falls
about 40% less. The gap in return to holding is not significant. It is a
managed way to own crypto, not a prediction. The edge has shrunk: on BTC and
ETH the Sharpe was 1.17 in the first half of the tape and 0.55 in the second,
and 2025 and 2026 were slightly negative. Sharpe here is measured over zero;
over approximate Treasury bill yields it is about 0.7 on the seven coins and
0.6 on BTC and ETH. An earlier registered gate on BTC, ETH and ZEC failed (ETH
and ZEC did not beat their controls), and that is why the held-out test was
run.

## Position cap

BTC and ETH. The cap scales gains and drops together; Sharpe stays at 0.87.

| Cap | Yearly return | Worst drop |
|---:|---:|---:|
| 30% | 6.4% | 9.3% |
| 40% (default) | 8.4% | 12.2% |
| 60% | 12.3% | 17.7% |
| 80% | 16.2% | 22.9% |
| 100% | 19.6% | 27.7% |
| Buy and hold, no sizing | 22.2% | 81.7% |

## No drawdown kill switch

A sticky halt at a 15% drop stops the book for good near a low. On nine coins
(the seven above, BTC and ETH):

| Cap | Coins halted | Ended better without the halt | BTC with / without |
|---:|---:|---:|---|
| 40% | 8 of 9 | 6 of 8 | never reached |
| 60% | 9 of 9 | 9 of 9 | +18% / +193% (halted March 2020) |
| 80% | 9 of 9 | 8 of 9 | +31% / +293% (halted January 2020) |

Risk is set before the trade, by the cap and by volatility, and the trend exit
closes the position.

## What does not work

| Idea | Result |
|---|---|
| Hourly signals | None clears 90 bps in 24 hours. Mean-reversion buys lose 36 bps (t = −3.8). Confidence does not rank outcomes (−0.05 to +0.02) |
| Hourly downtrend exit | BTC 291 round trips instead of 21; +8.8% a year became −1.5% |
| Trailing stops at 3, 6, 10 sigma | All lower the return |
| S3 daily bounce | BTC and ETH +1.41% a trade, t = 1.22. Seven unseen coins −0.84%, t = −0.97 |
| Order flow (removed) | Best decile earns −18 to +8 bps before about 90 bps of cost. After its label leak was fixed, the walk-forward missed its 0.70 bar on all four pairs |
| Funding extremes (R1, R2) | 15,156 prints over seven years stayed within −36 to +38 bps; the rules act at 80 |
| Dip buying inside an uptrend | −1.6% a year on unseen coins |
| 30/90/180 day momentum; sizing by trend strength | Close to the live rule, not better |
| 12-month trend, checked monthly | 286 coins: 2.8% a year against 4.3% |
| Stop 5, 10 or 20% under the entry | 286 coins: 2.4% a year at 10%, 3.2% at 20%, against 4.3%. BTC and ETH: 3.7% at 5%, against 8.5% |
| Half size 5% under the peak, a quarter at 10%, stop at 15% | BTC and ETH: 5.2% a year against 8.5%, same Sharpe. A lower cap does that without the rule |
| EWMA (0.94) volatility for sizing | Same Sharpe at a 30-day re-size; worse re-sized daily |
| Buy last week's worst tenth of coins | They lose another 1.4% a week to the average coin before costs (t = −4.5) |

**Closest challenger.** The 55-day breakout alone. On the 286 coins it had a
Sharpe of 1.01 against 0.72, and it led in both halves of the period. The pass
mark was written first: the lower bound of the yearly gap had to be above zero,
and it was −1.4%. On BTC and ETH it earned slightly less (8.2% against 8.5%).
It is not live.

## Before this change

The shipped engine closed 7 BTC trades in nine years and none from 2022. Of
about 1,000 hours a year with the trend up, 0 to 6 produced a buy: the
confidence floor removed most, then a fee hurdle compared a two-hour price
range with the cost of a position held for weeks.
