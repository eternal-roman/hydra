# Live harness

Drives `HydraAgent._place_order` through success, failure, rollback, stream
and restart paths, with Kraken stubbed or real. Required for any change to
order placement, fills, sizing, the journal or `HydraEngine` execution.

```bash
python tests/live_harness/harness.py --mode smoke       # imports and construction
python tests/live_harness/harness.py --mode mock        # CI gate; add --scenario H3 for one
python tests/live_harness/harness.py --mode validate    # real Kraken, no orders
python tests/live_harness/harness.py --mode live --i-understand-this-places-real-orders
```

Exit code 0 passed, 1 a scenario failed, 2 setup error. A `mock` run with
fewer than 30 scenarios is an error.

`live` places post-only orders far from the market and cancels them within
seconds. It cancels only orders it placed, never the rest of the account.

## Adding a scenario

Write `scenario_X9_name(h: Harness)` in `scenarios.py`, raise on failure, and
register it in `ALL_SCENARIOS` with a code that was never used before. Copy the
nearest one: `H1` for a success, `F1` for a failure. `_run_with_rollback_check`
asserts that every engine field returns to its value before the trade.

A field added to `HydraEngine.snapshot_position()` also goes in
`capture_engine_state()` (`state_comparator.py`), or rollback tests pass while
rollback is incomplete.

The harness never calls `run()`, disables the brain and never writes operator
state.
