# Contributing

HYDRA places real orders, so changes are small and proven.

1. Read [`CLAUDE.md`](CLAUDE.md), and [`docs/INDEX.md`](docs/INDEX.md) for the rest.
2. Set up from the README [Quick start](README.md#quick-start). Use demo or paper; live is not the first check.
3. Branch off `main`, one change per PR, CI green. Order-path changes also pass `harness.py --mode mock`.
4. A trading change shows its result from `python -m tools.strategy_lab`. No profit claim without unseen data behind it.
5. A new test must fail when the behavior breaks. Extend one before adding one.
6. A switch that defaults off stays off unless the PR says why.
7. Never commit `.env`, keys, journals or snapshots. Report security bugs through [Security Advisories](https://github.com/eternal-roman/hydra/security/advisories/new).
