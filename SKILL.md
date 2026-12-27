---
name: hydra-regime-trader
description: >
  HYDRA is a spot trading agent for Kraken CLI. It holds BTC/USD and ETH/USD while
  their daily trend is up, holds cash otherwise, sizes by volatility under a position
  cap, and places limit post-only orders. Use when running or reading a HYDRA session,
  explaining a trend decision or position size, or checking the Kraken CLI by hand. Not
  for other exchanges, derivatives, DeFi or strategies outside HYDRA.
---

# HYDRA formulas

The plan is [docs/TRADE_PLAN.md](docs/TRADE_PLAN.md) and its evidence is
[research/EVIDENCE.md](research/EVIDENCE.md). Rules for changing code are in
[CLAUDE.md](CLAUDE.md).

## Daily trend (what trades)

```
score  = 0.4·[close > SMA200] + 0.4·[EMA20 > EMA100] + 0.2·channel
channel = 1 after a close above the prior 55 closes, 0 after one below the prior 20
long    = score ≥ 0.6                      completed UTC days only, 210 needed
vol     = stdev of the last 21 daily log returns × √365 × 100
size    = equity × cap × clamp(30 / vol, 0.2, 1)
re-size = every 30 days if |held / target − 1| > 10%
```

## Hourly engine (only with `HYDRA_TREND_OVERLAY=0`, no measured edge)

| Regime | Rule | Strategy |
|---|---|---|
| VOLATILE | ATR% > 1.8 × its median, or Bollinger width > 1.8 × its median | GRID |
| TREND_UP | EMA20 > EMA50 × 1.005 and price > EMA20 | MOMENTUM |
| TREND_DOWN | EMA20 < EMA50 × 0.995 and price < EMA20 | DEFENSIVE |
| RANGING | otherwise | MEAN_REVERSION |

RSI(14) and ATR(14) use Wilder smoothing. Bollinger(20, 2) uses population
variance. MACD is 12/26/9.

```
t     = (confidence − 0.65) / 0.35
kelly = (0.10 + 0.90·t) × multiplier       0.25 conservative, 0.50 competition
size  = kelly × balance, then capped at the position cap
```

A buy also needs an expected move of at least twice the round trip cost
(`2 × maker fee + spread buffer`). A sell ignores confidence.

## By hand

```bash
kraken --version                     # 0.4.1
kraken ticker BTC/USD -o json
kraken open-orders -o json
kraken balance -o json
kraken order buy BTC/USD 0.0001 --type limit --price 65000.0 --oflags post --validate
```

Wait 2 seconds between REST calls. Never send a market order.
