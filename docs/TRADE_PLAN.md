# Trade plan and trade cycle

This is the plan Hydra trades, and the routine an operator follows each
session. Each rule says where its evidence comes from: a test in this
repository, or written trading lore that has **not** been tested here. Treat
the second kind as a hypothesis, not a fact.

## What the evidence says wins on a retail spot account

People who made lasting money trading crypto spot mostly did one of four
things:

1. They held the asset through its uptrends.
2. They provided liquidity (market making).
3. They ran infrastructure or carry trades.
4. They had an information edge.

Only the first is open to a retail spot account on Kraken behind a 2-second
REST floor. The question is how to hold crypto's upside without its 75–90%
drawdowns. The record of the best-known traders and the tests in this repo
agree on the answer: **follow the trend on a slow clock, size by volatility,
and cut the position when the trend breaks.**

| Principle (who) | Tested here? | Result | In Hydra |
|---|---|---|---|
| Trade with the major trend; the 200-day line (Paul Tudor Jones, Faber) | yes: K3, K3b on independent monthly BTC 2013–2024 | Timing alone ≈ buy-and-hold Sharpe (0.83 vs 0.82), but max drawdown 70% vs 79% | Overlay term: `close > SMA200`. It filters the 1h engine |
| Breakouts and channel exits (Donchian; Dennis and the Turtles) | in the ensemble only | Not tested on its own here | Overlay term: Donchian 55-day in / 20-day out |
| Moving-average trend (Seykota; EMA crossovers) | in the ensemble only | Not tested on its own here | Overlay term: `EMA20 > EMA100` |
| Size by volatility, not conviction (Turtle "N", Van Tharp) | yes: K3b | **Largest single effect**: Sharpe 0.82 → 0.98, drawdown 79% → 50% | Overlay size: `vm = clamp(target vol / realised vol, 0.2, 1)` |
| Trend + volatility sizing together | yes: K3b, registered before it ran | Sharpe 1.05 vs 0.98, drawdown 33% vs 50%. Wins 3 of 3 sub-periods. **Not significant** (range −0.13…+0.37) | Not a second engine. The overlay uses the ensemble as a filter on the 1h rails |
| Cut losses; exit when the trend breaks (Livermore, Seykota) | yes (as above) | The drawdown cut is the main benefit | Overlay flattens an open book when the daily score drops below 0.6 |
| Let winners run, but keep the bet the same size | yes: K3b post-hoc at the 0.40 cap | Never trimming: drawdown 58%, the 15% breaker trips in year one. Monthly re-sizing: 14% drawdown, never trips | Not used. The 1h engine does not trim a winner back to a target |
| Pyramid into winners (Livermore, Turtles) | indirectly (as above) | Growing exposure into a rally is what blew the drawdown up | **Not used** |
| Few, patient trades (Livermore: "the big money is in the sitting") | yes: engine history | The 1h engine traded 11 times in 3 years and earned +1%. Its patience was not the problem; it never held the trend | 1h rails, with the daily overlay as a filter. The overlay does not replace the 1h clock |
| Never risk ruin (Jones: "defense first") | n/a (risk rule) | — | Spot only, no leverage. A drawdown limit sells the book only when Settings sets one |
| Systematic, no discretionary overrides (the Turtle experiment; Dunn, Henry) | n/a | Overrides make live trading differ from what was tested | The optional brain and R1–R11 can veto or exit. They cannot open from an engine HOLD |
| Predict the next candle (quant / HFT) | yes: quantum kernel + classical models on real Kraken bars | AUC 0.50–0.51: no information | **Killed** |
| Buy the dip / mean reversion (S3) | yes: 69-trade ledger | Positive but not significant (BTC t = 0.74, ETH t = 1.59) | Shadow only, no orders |
| Concentrate when conviction is high (Druckenmiller, Soros) | no | No measure of conviction survived testing here | Not used |
| Trade less, lose less (Barber & Odean) | lore | — | 1h clock; companion proposals are paper by default |

**Honest limits.**

- The independent tests are monthly and BTC-only.
- Nothing here predicts prices. The live path is capital preservation on
  the 1h rails. It is not a proven growth edge.

## The trade plan

Every pair runs the 1h rails engine. There is no second engine.

| Rule | Value |
|---|---|
| Universe | BTC/USD, ETH/USD (`--pairs auto` adds other held assets; ZEC is not added). Each pair is one engine. |
| Clock | The 1h bar. The daily ensemble is a filter on that bar. |
| Signal | Regime map: Momentum, Mean Reversion, Grid, or Defensive. Hold-through then keeps a TREND_UP ride and flattens a downtrend. |
| Daily overlay | `0.4·[close > SMA200] + 0.4·[EMA20 > EMA100] + 0.2·[Donchian 55-in / 20-out]`. Score ≥ 0.6 is long. Below that, a new BUY is blocked and an open book is flattened. `None` (warmup, or `HYDRA_TREND_OVERLAY=0`) leaves the 1h path unchanged. |
| Entry | Post-only limit at the touch; re-priced if the market leaves it (`HYDRA_ORDER_REPRICE_*`) |
| Size | Kelly on confidence, then the overlay vol multiplier. Conviction sizing, when the overlay is long, can lift the entry toward the position cap. The gross-inventory cap still binds. |
| Exit | A full close. Hold-through, the overlay flatten, the optional brain, and a drawdown limit that Settings has turned on. |
| Drawdown limit | Off unless Settings sets one (5–50%). At that percent the engine sells the open book and blocks new buys until reset. Off leaves the dip unrealized. |
| Not part of the plan | A daily long-or-flat book, a 30-day resize, dip buying, pyramiding, leverage |

## The session

1. The dashboard is green: candle, ticker, balance and execution streams are
   healthy, and the dashboard is authenticated.
2. If a drawdown limit is set and an engine or the portfolio is halted, read
   why before setting `HYDRA_RESET_CIRCUIT_BREAKER=1` for one restart. The
   reset starts a new drawdown epoch. Unset the variable after that start.
3. Check for resting orders: no `PLACED` row older than the reprice window
   without a reason.
4. Review the journal for fills, reasons, and fees. The 1h engine decides
   on each bar. The daily overlay only blocks, flattens, or resizes.

## Hold-through rails (the 1h engine)

**Default ON** for every pair. Kill: `HYDRA_HOLD_THROUGH=0`. **Code:** `HydraEngine._apply_hold_through` · **Tests:** `tests/test_hold_through.py`

Product default after multi-pair causal bakeoffs (fees-on, next-bar fills).
Replaces opt-in `HYDRA_REGIME_SELECTIVE` (weaker floor, no ride-through).

### What this hardens

| Rule | Sanded danger | Kept capability |
|------|---------------|-----------------|
| BUY only in `TREND_UP` | Chop / ranging / volatile entries | Momentum path when trend is real |
| BUY conf ≥ **0.65** | Low-conf churn (0.55 re-opened losses) | Matches competition sizer floor |
| Long + `TREND_DOWN` (or `VOLATILE` with the EMA downtrend underneath) → force SELL | Bag-holding dumps | Defensive flatten (session CB still separate) |
| Mid-`TREND_UP` SELL → HOLD unless extreme overbought | Noise fade-outs that cut winners | Extreme-RSI / reason-tagged exits still fire |

Friction gate, drawdown limit (when Settings sets one), limit post-only,
Kelly sizing, AI brain, and R1–R11 are **unchanged**. Rails re-apply on
`execute_signal` so brain / coordinator cannot bypass.

### Decision tree

```
one closed 1h bar, per pair
  │
  ├─ regime from ATR, Bollinger, and the EMA pair
  ├─ strategy from the regime map
  ├─ signal from that strategy
  └─ hold-through, then the fill
        │
        ├─ rules force-hold                         → HOLD
        ├─ long + downtrend                         → SELL (force_flatten)
        │     TREND_DOWN, or VOLATILE with EMA20<EMA50 and price<EMA20
        ├─ long + daily score < 0.6                 → SELL (daily_trend_exit)
        ├─ BUY + daily score < 0.6                  → HOLD
        ├─ BUY + not TREND_UP                       → HOLD
        ├─ BUY + TREND_UP + conf < 0.65             → HOLD
        ├─ BUY + TREND_UP + conf ≥ 0.65             → BUY
        ├─ long + TREND_UP + SELL
        │     extreme overbought, QFE, halt, or cross-pair → SELL
        │     else                                  → HOLD (ride)
        └─ else                                     → pass through

A daily score of None (warmup, or the overlay switch off) skips the
daily branches. After this rail, a drawdown limit that is on can halt
new buys and flatten an open book. A BUY then has to clear the friction
hurdle. Size is Kelly, then the overlay vol multiplier. A SELL closes
the whole book. execute_signal runs this same rail again unless the
engine is already halted.
```

### Cutoffs (evidence)

| | Value | Why |
|--|------:|-----|
| BUY min conf | **0.65** | ≈ p90 of TREND_UP BUY conf on 1h tape; multi-pair h12 mean ≥ 0; matches sizer |
| Flatten floor | **0.65** | Display only — always flatten TREND_DOWN |
| Mid-trend exit | **reason only** | Conf path anti-predictive / unreachable at 0.85 |

### What this is *not*

- **Not a profit claim.** Absolute alpha unproven; rails are relative defense +
  capture discipline on historical windows.
- **Not a pair delist.** Isolation studies show **strategy + window**
  limits, not “bad instruments.”
- **Not extra TA.** ADX / HTF SMA / ATR trail / swing HH / squeeze failed the
  multi-pair bar (e.g. ADX helped SOL/bridge, hurt BTC). Do not ship as
  global defaults.
- **Not deregulation.** Turning rails off (`=0`) is for research / base-path
  unit tests — not a live “unlock alpha” switch.

### Ops

```bash
python hydra_agent.py --mode competition --resume   # rails on (default)
set HYDRA_HOLD_THROUGH=0                            # raw engine (research)
python -m pytest tests/test_hold_through.py -q
```

## What this plan will not do

- Short a falling market. The book is spot only.
- Promise a profit. The rails are capital preservation. The daily overlay
  is a filter on them.
- Turn a small account into a large one. The tested edge is risk control,
  not a forecast.
