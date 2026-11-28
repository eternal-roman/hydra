# Contributing

Thanks for interest in HYDRA. This project is small and safety-sensitive (live order paths).

## Before you change code

1. Read [`CLAUDE.md`](CLAUDE.md) (spot-only, limit post-only, 2s REST, 15% BUY-halt breaker). Other homes: [`docs/INDEX.md`](docs/INDEX.md).
2. Install, offline demo, paper, and live commands are in the README [Quick start](README.md#quick-start). Prefer paper for exchange-shaped experiments. Live is not the first check.
3. Never commit `.env`, keys, journals, or snapshots.
4. Do not claim strategy “alpha” in docs without a causal historical retest and an out-of-sample note. The default engine path has **not** proven positive absolute return on the published SOL windows.

## Development

Test commands are in the README [Testing](README.md#testing) section (pytest, mock harness, dashboard build). When you touch hold-through, also run:

```bash
python -m pytest tests/test_hold_through.py -q
```

## Pull requests

- Branch off `main`; one logical change per PR.
- Keep CI green (`engine-tests` + `dashboard-build`).
- Execution-path changes **must** pass `harness.py --mode mock`.
- Version bumps: update every site listed in `CLAUDE.md` (or run `python scripts/check_release_alignment.py`).
- Kill switches that default **off** stay off unless the PR explicitly changes the default and documents why.
- Do not open public issues for security bugs — use [Security Advisories](https://github.com/eternal-roman/hydra/security/advisories/new).

## Style

[`CLAUDE.md`](CLAUDE.md) is the rule text: stdlib-only engine and flywheel, SKIP for soft gates and BLOCK only for hard stops, and docs that match the code (default-off flags, BUY-only breaker, no absolute-profit claim without evidence).
