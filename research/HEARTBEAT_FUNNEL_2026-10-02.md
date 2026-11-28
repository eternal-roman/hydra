# Heartbeat funnel — 2026-10-02

Cycle question: which published HFT mechanisms can raise heartbeat's
out-of-sample AUC on its own bounce label, and which of those can
change trade-level returns.

No order path was added. Historical weight files were not overwritten.

## Anomalies (quoted)

| id | anomaly | numbers | source |
|---|---|---|---|
| H-leak | The 2026-07 PASS scored resolved events | BTC fold AUCs 0.90, 0.55, 0.84 (mean 0.76); ETH 0.73, 0.77, 0.69 (mean 0.73). Null tapes reach AUC ~0.60 with that leak | `research/ORDER_FLOW_S3_RESULTS.md`; `heartbeat/tests/test_labeler.py` |
| H-cal | Uncalibrated P(up) is piled at the ceiling | BTC bounce+3 AUC 0.55; bin 0.9–1.0 holds 28/69 events at observed frequency 0.50 | `heartbeat/evidence/real_tape/eval_BTC_USD_1h.md` |
| H-shape | The fitted "flow" model is led by candle shape | ETH weights clv +0.885 vs ofi +0.033. corr(CLV, signed taker flow) BTC 0.274, ETH 0.176 | `heartbeat/evidence/ABI_FUNNEL_2026-07-18.md` |
| H-book | The engine book this confirmer would gate is empty | 0 BUY fills / 365d on BTC and ETH. S3+heartbeat bakeoff n(A)=1, INCONCLUSIVE | `heartbeat/evidence/bakeoffs/engine_buy_cooccurrence.json`; `s3_heartbeat_confirmer.json` |

## Re-run (fixed labeler, stored Kraken tape)

Replay of `heartbeat/data/*/1h/tape` through the current posterior with
tiers 0 and 1 enabled. Checkpoints with `idx >= resolve_idx` dropped.
Walk-forward is the package default (L2 logistic, min train 20, 4 folds).
Only folds 3 and 4 had enough train events. Full rows:
`research/data/abi/heartbeat_leakfix_2026-10-02.json`.

| pair | events | still open at bounce+3 | tier-0 mean AUC | tier 0+1 mean AUC | fold AUCs, tier 0 (n) |
|---|---|---|---|---|---|
| BTC/USD | 69 | 35 (16 rev / 19 fake) | 0.38 | 0.38 | 0.10 (7), 0.67 (7) |
| ETH/USD | 77 | 39 (17 / 22) | 0.63 | 0.55 | 0.67 (7), 0.60 (11) |
| SOL/USD | 80 | 43 (19 / 24) | 0.42 | 0.67 | 0.73 (8), 0.11 (11) |
| ZEC/USD | 75 | 46 (20 / 26) | 0.38 | 0.38 | 0.50 (9), 0.25 (10) |

Promote bar in `heartbeat/config/default.yaml` is AUC 0.70. Nothing clears
it. SOL's tier 0+1 mean of 0.67 is one fold at 0.87 (n=8) and one at 0.46
(n=11) with 10 features on ~20 training events. That is the same fold
instability that failed SOL in July. Tier 1 is killed as an add-on to
this label.

Tape size of the replay: BTC 4,793,798 trades, ETH 2,060,433, SOL
1,841,495, ZEC 1,488,833.

## What the HFT literature actually measures

These are the families with primary-paper mechanics. None of them is a
multi-hour directional classifier, and none publishes an after-cost
profit for a trader limited to public prints on a one-hour clock.

1. **Inventory-aware quoting (Avellaneda–Stoikov 2008).** The controlled
   state is inventory and time left. Reservation price
   `r = s − q γ σ² (T−t)`, spread about
   `γ σ² (T−t) + (2/γ) ln(1+γ/k)`. The mid is a driftless Brownian
   motion: the model has no directional opinion. Their only published
   comparison is an inside-the-model simulation with no fees and no
   adverse selection, and there the inventory policy makes less money
   with less variance than symmetric quotes
   ([High-frequency trading in a limit order book](https://math.nyu.edu/~avellane/HighFrequencyTrading.pdf)).
   Guéant, Lehalle, and Fernandez-Tapia add adverse selection as a
   widening of both quotes
   ([arXiv:1105.3115](https://ar5iv.labs.arxiv.org/html/1105.3115)).

2. **Order-flow imbalance as same-bucket impact (Cont, Kukanov, Stoikov
   2014).** OFI is the net change in the best bid and ask queues
   (limits, cancels, and trades). On 50 S&P names, April 2010, average
   R² is 65% for the mid-price change *inside the same 10-second
   bucket*; a quadratic term lifts that to 68%. Event autocorrelations
   are already small at 10 seconds. Dropping price-changing events,
   which can make the regression partly tautological, leaves R² in the
   35–60% range
   ([arXiv:1011.6402](https://ar5iv.labs.arxiv.org/html/1011.6402)).
   Heartbeat's `ofi` is trade-sign volume only. It omits the queue
   changes that paper found carry the relation, and the book features
   that would see them (`book_imbalance`, `cancel_asymmetry`) return
   None.

3. **The forecast, as opposed to the same-bucket fit (Cont, Cucuringu,
   Zhang).** Best-level OFI still explains ~65% of *contemporaneous*
   one-minute equity returns out of sample. Lagged own-stock OFI
   forecasting the *next* minute has out-of-sample R² of −0.37
   (best level) and −0.36 (integrated multi-level). Cross-asset lags
   raise that only to −0.10. The authors' cost-free forecast portfolio
   goes from 0.21 to 0.43 annualized, and they say the strategy ignores
   trading costs. The cross-asset forecast is a few minutes long and
   fades by the 2–30 minute horizons they test
   ([arXiv:2112.13213](https://ar5iv.labs.arxiv.org/html/2112.13213),
   Table 8).

4. **Micro-price and queue imbalance.** Stoikov's micro-price is the
   expected future mid given top-of-book imbalance and the spread, and
   it beats the mid and the weighted mid at 60, 300, and 600 seconds
   on the author's BAC/CVX comparison. No after-cost P&L is in the
   abstract
   ([SSRN 2970694](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2970694)).
   Gould and Bonart's queue imbalance predicts the *next mid-price
   change*, with a large lift versus a coin flip on large-tick names
   and a small one on small-tick names, and no net-of-spread P&L
   ([arXiv:1512.03492](https://ar5iv.labs.arxiv.org/html/1512.03492)).
   Crypto books are small-tick. The signal is one price change, not
   three hours.

5. **Queue-reactive books (Huang, Lehalle, Rosenbaum).** Intensities
   depend on current queue sizes. A purely endogenous book for France
   Telecom produces 5 bps of 10-minute volatility against 14 bps in the
   data, because imbalance mean-reverts after a depletion. Most of the
   price path has to be treated as an exogenous reset
   ([arXiv:1312.0563](https://ar5iv.labs.arxiv.org/html/1312.0563)).

6. **Trade-sign memory cancels in the price (Lillo–Farmer; Bouchaud,
   Gefen, Potters, Wyart).** Signs are long-memory (power-law
   autocorrelation, α around 0.6 on the LSE). Returns stay close to
   white because liquidity and size fluctuate the other way. After
   removing half the spread, the signed-move asymmetry on France
   Telecom nearly vanishes
   ([cond-mat/0311053](https://arxiv.org/abs/cond-mat/0311053),
   [cond-mat/0307332](https://arxiv.org/abs/cond-mat/0307332)).
   A Hawkes fit of E-mini mid changes sits at branching ratio 1, which
   is critical reflexivity of the event rate, not a signed forecast
   ([arXiv:1302.1405](https://arxiv.org/abs/1302.1405)).

7. **Square-root metaorder impact.** Peak impact is on the order of
   `σ √(Q/V)`. On identified Bitcoin metaorders the exponent is about
   1/2, and statistical arbitrage sits under the 60 bp MtGox fee
   ([arXiv:1412.4503](https://arxiv.org/abs/1412.4503)). Public prints
   do not label the parent order. Post-trade decay on labeled US equity
   metaorders leaves about two-thirds of peak impact at the same-day
   close ([arXiv:1901.05332](https://arxiv.org/abs/1901.05332)). That
   is an execution-cost law.

8. **Kyle's lambda and the Glosten–Milgrom spread are the market
   maker's break-even, not a signal to chase the last print.** In Kyle
   (1985) the price is the conditional expectation of value and looks
   driftless to anyone who does not see the insider's signal. In
   Glosten–Milgrom (1985) the spread is `E[V|buy] − E[V|sell]`, and if
   informed flow is too heavy the market shuts.

9. **VPIN.** Easley, López de Prado, and O'Hara built it as a
   volume-time toxicity gauge. Andersen and Bondarenko find no
   incremental forecast of future volatility once volume and realized
   volatility are controlled, and on 6 May 2010 the series was not a
   historical extreme
   ([CREATES 2013-42](https://repec.econ.au.dk/repec/creates/rp/13/rp13_42.pdf)).
   Heartbeat already has true aggressor signs, which is the better
   classification. Another imbalance of those same signs is the feature
   it already fits.

10. **Lead-lag.** CAC40 futures led French stocks by about a second in
    2010. A market-order follower was right on 60–64% of next midquotes
    and lost 2.7–3.4 bps once the spread was paid
    ([arXiv:1111.7103](https://arxiv.org/pdf/1111.7103)). A Bitcoin–
    Cardano tick study finds a lead of 16–118 seconds (mean 56.5) and
    reports no after-cost result. Heartbeat's `btc_lead` stub assumes a
    1–3 hour lag, which is the wrong clock, and it is unwired.

## Frames

| frame | domain | test | result |
|---|---|---|---|
| F-T1 | informed-trade size and stop-run absorption (already coded, dark) | same walk-forward, tier 1 added | **KILLED** on this label. No pair clears 0.70. SOL's mean lift is one small fold |
| F-VPIN | volume-clock toxicity as a second OFI | not run | **KILLED without a run.** The incremental-volatility claim failed its own replication, and the input is the signed volume heartbeat already uses |
| F-OFI-book | queueing: depth-normalized touch imbalance | needs L2, which the feed does not store | **Not testable on this tape.** The published object is same-bucket impact. The one-minute-ahead equity forecast has negative R² |
| F-lead | epidemiology of a fast leader | needs a seconds-scale BTC series inside the alt candle | **Not this label.** Published equity lead-lag loses the spread. The stub's 1–3h lag is the wrong horizon |

## What this does to trade-level returns

Heartbeat cannot change a trade that is not taken. The production book
took 0 BUY fills in 365 days under the rails. The S3 confirmer bakeoff
had one baseline trade. S3 X1 itself remains statistically unestablished
(BTC t=0.74, ETH t=1.59). A higher P(up) on a three-hour bounce label
would still be a shadow co-log until a pre-registered bakeoff with
enough trades.

The HFT P&L identity is spread captured, minus adverse selection, minus
inventory cost, minus fees. Hydra places one post-only limit on a
directional signal. It does not quote both sides, it does not hold
queue position, and the 2-second REST floor plus a one-hour decision
bar sit outside the horizon where the papers above still see a forecast.

## Left open, and not a heartbeat patch

- Run `python tools/trend_sleeve_gate.py --engine` on the real history
  store. That is the pre-registered candidate with a risk rationale.
  It is still untested on that store.
- Keep the S3 shadow window as the authority on X1. The confirmer
  bakeoff stays inconclusive until it has power (the registration
  asked for n≥15).
