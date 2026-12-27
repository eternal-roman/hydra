---
name: bakeoff
description: Use when the user says /bakeoff, or asks to evaluate whether a new signal, data stream, gate, or strategy variant improves HYDRA's trade outcomes — "does X give us edge", "test X against the current system", "should we integrate X". Also use before wiring any research subsystem's output into engine/agent decisions.
---

# Bake-off: does this idea beat the live rule?

1. **Look it up.** `python -m tools.strategy_lab list` and
   `research/EVIDENCE.md`. A failed idea is not retried unless something about
   it changed; say what.
2. **Write it** as a function in `tools/strategy_lab.py`: daily bars in, a wish
   from 0 to 1 per day out. Explore on BTC, ETH and ZEC only. Never look at
   results on the held-out coins while designing.
3. **Test once:** `python -m tools.strategy_lab test <idea>`. Same costs,
   sizing and coins as the live rule. The verdict goes to
   `research/ledger.json` whichever way it falls. Every recorded test raises
   the bar for the next one, so do not test ten variants to keep the best.
4. **Report** the verdict, the numbers and the checks that failed. A FAIL with
   better numbers than the live rule is still a FAIL; say that it could be luck.

An idea the lab cannot express (hourly data, order flow) needs its own script
that keeps the same discipline: criteria written before the held-out run, 50 bps
a side, the opposite of the idea as a control, fills on a later bar, at least 30
trades, and an entry in the ledger. Check new data against a second source
before trusting a result.

**After a PASS:** put the rule in `HydraEngine`, replay it through
`BacktestRunner` and match the lab, extend the reference check in
`tests/test_trend.py`, run it in paper, then update `docs/TRADE_PLAN.md` and
`research/EVIDENCE.md`. Entries may be gated; exits never are.
