# Evidence

What was measured, how, and what it does not prove. Every number is net of
costs. New ideas go through `python -m tools.strategy_lab`; verdicts are in
[ledger.json](ledger.json). `python -m tools.strategy_lab evidence 2026-11`
prints every table that has a Sharpe column (the first run downloads about
20,000 small files).

**Tape:** Binance spot bars, 2017-08 to 2026-11. Kraken and Binance daily
returns correlate at 0.9998 (median price gap 4 bps).
**Cost:** 50 bps a side: Kraken Pro tier 1 maker fee of 40 bps (since
2026-07-09) plus 10 bps slippage.
**T-bills:** the 3-month rate by month, [tbill_3m.csv](tbill_3m.csv) (FRED
TB3MS): 2.7% a year on average over these days, 4.1% in November 2026. "Over
T-bills" is the Sharpe ratio after subtracting it. Zero there means a book did
no better than safe cash.

## What Hydra trades: the daily trend

The rule was designed on BTC and ETH. The pass criteria were written down
before the seven other coins (SOL, XRP, LTC, ADA, LINK, BNB, DOGE) were read.
All six passed. At the default 40% cap:

| Seven unseen coins, equal weight | Yearly return | Sharpe | Over T-bills | Worst drop |
|---|---:|---:|---:|---:|
| Daily trend | 9.0% | 1.01 | 0.70 | 13.1% |
| Always in, same sizing | 11.7% | 0.86 | 0.66 | 22.5% |
| Opposite of the trend | 0.1% | 0.06 | −0.26 | 20.7% |

- All seven coins made money.
- 95% bootstrap range for the yearly mean: 1.9% to 16.6% with 20-day blocks,
  0.6% to 19.2% with 120-day blocks, which suit positions held for months.
- By year, 2018 to 2026: −3, 6, 20, 42, −3, 5, 21, −4, −1%.
- With the old hourly exits, the trend made 0.7% a year.
- The shipped engine is a separate implementation. Replayed on this tape
  through `BacktestRunner`, it gives 8.9%, 0.99 and 13.1%.

**Delisted coins.** Every coin above still trades, which flatters the rule. So
it was run, unchanged, on every other Binance coin listed before 2022 with 575
days of bars, each to its last bar. That is 286 coins; 131 are since delisted,
meaning their bars end more than 30 days before the tape does. Stablecoins,
wrapped and leveraged tokens are left out. A reused ticker counts as two coins.

| Equal weight | Yearly return | Sharpe | Over T-bills | Worst drop |
|---|---:|---:|---:|---:|
| Daily trend, all 286 | 4.3% | 0.72 | 0.27 | 10.7% |
| Always in, all 286 | 4.2% | 0.43 | 0.18 | 25.1% |
| Daily trend, the 131 delisted | 3.6% | 0.51 | 0.14 | 16.0% |
| Always in, the 131 delisted | −0.1% | 0.05 | −0.19 | 49.3% |

The rule cuts losses, and survivorship did not create that. The return on a
coin picked at random is about half of what the seven survivors showed, a
little better than T-bills, and 64% of coins made money. From September 2026
the delisted rows are one coin alone (QUICK), which took the drop from 10.7% to
16.0%. Delisted is not always dead: some tickers were renamed (EOS to A, MATIC
to POL, NANO to XNO, BTT to BTTC) and XMR trades elsewhere.

**What this is not.** It earns less than holding at the same size and falls
about 40% less. The gap in return to holding is not significant. It is a
managed way to own crypto, not a prediction. The edge has shrunk: on BTC and
ETH the Sharpe was 1.17 in the first half of the tape and 0.55 in the second,
and 2025 and 2026 were slightly negative. An earlier registered gate on BTC,
ETH and ZEC failed (ETH and ZEC did not beat their controls), and that is why
the held-out test was run.

## Position cap

BTC and ETH. The cap scales gains and drops together; Sharpe stays near 0.87.

| Cap | Yearly return | Sharpe | Over T-bills | Worst drop |
|---:|---:|---:|---:|---:|
| 30% | 6.4% | 0.87 | 0.51 | 9.6% |
| 40% (default) | 8.5% | 0.87 | 0.60 | 12.6% |
| 60% | 12.4% | 0.87 | 0.69 | 18.2% |
| 80% | 16.2% | 0.88 | 0.74 | 23.5% |
| 100% | 19.8% | 0.88 | 0.76 | 28.4% |
| Buy and hold, no sizing | 22.0% | 0.64 | 0.60 | 81.3% |

## Idle cash

At a 40% cap most of the account is cash, and it earns nothing unless you
arrange it. Over T-bills the default therefore scores no better than buy and
hold. Paying the idle cash adds 1.4 to 2.6% a year.

| BTC and ETH, 40% of the whole account at most | Yearly return | Sharpe | Over T-bills | Worst drop |
|---|---:|---:|---:|---:|
| Idle cash earns nothing (as shipped) | 8.5% | 0.87 | 0.60 | 12.6% |
| Idle cash earns 2% a year | 10.4% | 1.05 | 0.78 | 11.7% |
| Idle cash earns the T-bill rate | 11.1% | 1.11 | 0.83 | 10.3% |
| 42% on Kraken at a 95% cap, 58% in T-bills | 9.9% | 1.04 | 0.76 | 10.7% |

How to do it: [Idle cash](../docs/REFERENCE.md#idle-cash). The table assumes
the rate is paid on all idle cash, before tax.

## Other held coins

Pairs that share a quote split its cash equally, so a third pair takes a third
of it. Each of the 286 coins was tried beside BTC and ETH on the same days: the
book lost 0.9% a year on average and was better for 28% of them. The seven
survivors are the exception (0.4% a year better on average), and nobody knew
in advance which coins those would be. So `--pairs auto` trades BTC and ETH
only, unless `HYDRA_AUTO_SATELLITES=1`.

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

| Half the live vote, half the 55-day breakout | 17 unseen coins: 5.8% a year against 6.0%, Sharpe 0.92 against 0.78. The yearly gap could be as low as −3.0%, so it fails |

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
