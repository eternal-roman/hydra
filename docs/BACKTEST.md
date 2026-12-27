# Backtesting

Backtests replay the live `HydraEngine` (and the coordinator) on recorded or
synthetic bars. The AI brain is not in the replay. A good backtest is not
permission to go live: strategy ideas are judged by
`python -m tools.strategy_lab` against [the evidence](../research/EVIDENCE.md).

## Run one

Dashboard: **RESEARCH** tab. *Dataset* shows what `hydra_history.sqlite`
covers; *Lab* runs a preset over a window.

```python
import json
from hydra_backtest import BacktestConfig, BacktestRunner

cfg = BacktestConfig(
    name="btc", pairs=("BTC/USD",), mode="competition", data_source="sqlite",
    data_source_params_json=json.dumps({"db_path": "hydra_history.sqlite", "grain_sec": 3600}),
)
result = BacktestRunner(cfg).run()
print(result.status, result.metrics.total_return_pct, result.metrics.max_drawdown_pct)
```

- `sqlite` runs the daily trend, as live does. Daily closes before the window
  warm it up; without 210 of them the pair cannot enter.
- `synthetic` runs the hourly engine, for testing machinery. It says nothing
  about markets.
- Fees default to 40 bps a side. Orders are post-only: they fill on a later
  bar that trades through the limit, or not at all.
- `python -m tools.refresh_history` brings the sqlite store up to date.

## Invariants

| | Rule | Where |
|---|---|---|
| I1 | Never blocks the live tick | `BacktestWorkerPool` threads; brain tools go through the pool |
| I2 | Builds its own engines; never touches the agent's | `BacktestRunner.__init__` |
| I3 | Writes only under `.hydra-experiments/` | `ExperimentStore` |
| I4 | Daemon threads | `BacktestWorkerPool` |
| I5 | Errors go to `hydra_backtest_errors.log`, never to the tick loop | worker loop |
| I6 | `HYDRA_BACKTEST_DISABLED=1` removes the subsystem | mount in `HydraAgent` |
| I7 | Same candles, same signals as the engine alone | `tests/test_backtest_drift.py` |
| I10 | Historical fetches keep the 2 s REST floor and are cached | `KrakenHistoricalSource` |
| I11 | 2 workers (4 at most), 20 queued, 50 a day | pool, `QuotaTracker` |
| I12 | Results carry git sha, parameter hash, data hash, seed, version | `BacktestConfig` |

I8 and I9 covered an AI reviewer that no longer exists. Nothing applies code or
parameters by itself; `HydraTuner.apply_external_param_update` is manual and
has one step of undo.

## Brain access

`HYDRA_BRAIN_TOOLS_ENABLED=1` lets the analyst and risk manager run backtests
while they deliberate: 10 a day each, 3 at once, 50 a day in all.
