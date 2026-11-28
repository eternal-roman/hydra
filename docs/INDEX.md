# Markdown map

Product docs live in `docs/`. Research lives in `research/`.
Anything else stays where a loader, a package, or a citation already points.
If a rule is in [`CLAUDE.md`](../CLAUDE.md), link it. Do not paste it again.

## docs/

| File | What it is |
|---|---|
| [INDEX.md](INDEX.md) | This map |
| [REFERENCE.md](REFERENCE.md) | Modules, env flags, state-file owners. CLAUDE.md points here. Do not drop rows. |
| [TRADE_PLAN.md](TRADE_PLAN.md) | The plan each pair trades, and the evidence behind each rule |
| [BACKTEST.md](BACKTEST.md) | Runbook plus design archive. Code cites the section numbers. |
| [COMPANION_SPEC.md](COMPANION_SPEC.md) | Companion system spec |

## Root (these six only)

| File | Why it stays at the root |
|---|---|
| [README.md](../README.md) | Landing page. How-to commands live here, not in a second copy. |
| [CLAUDE.md](../CLAUDE.md) | Agent hot index and a version site. Not a second product manual. |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | Contributor checklist. It points at the README for commands. |
| [CHANGELOG.md](../CHANGELOG.md) | Release history. The alignment script reads the latest header. |
| [SECURITY.md](../SECURITY.md) | Private vulnerability reports and secret-handling rules |
| [SKILL.md](../SKILL.md) | Trading formulas and risk rules |

## Next to the code

| File | Why it stays |
|---|---|
| [heartbeat/README.md](../heartbeat/README.md) | Package readme (`pyproject.toml` `readme`) |
| [research/ORDER_FLOW_S3_RESULTS.md](../research/ORDER_FLOW_S3_RESULTS.md) | Current order-flow and S3 results. The old name was `heartbeat/HONEST_FINDINGS.md`. |
| [heartbeat/evidence/](../heartbeat/evidence/) | Dated funnel notes, `real_tape/eval_*` reports, and bakeoff `*REGISTRATION.md` files. Evidence, not duplicates. |
| [s3bounce/README.md](../s3bounce/README.md) | Package readme (`pyproject.toml` `readme`) |
| [tests/live_harness/README.md](../tests/live_harness/README.md) | Harness modes and the scenario catalog |

## research/

| File | What it is |
|---|---|
| [RETAIL_CRYPTO_EDGE_2026.md](../research/RETAIL_CRYPTO_EDGE_2026.md) | Retail-edge paper. Operator Q&A is the [appendix](../research/RETAIL_CRYPTO_EDGE_2026.md#appendix-operator-qa), not a separate file. |
| [S3_BOUNCE_EDGE_2026.md](../research/S3_BOUNCE_EDGE_2026.md) | S3 bounce paper |
| [ABI_FUNNEL_2026-10-01.md](../research/ABI_FUNNEL_2026-10-01.md) | Decision-path funnel for 2026-10-01. Earlier funnels stay under `heartbeat/evidence/`. |
| [research/data/](../research/data/) | Study data. Registration files stay beside the gate they freeze: [trend_sleeve_REGISTRATION.md](../research/data/trend_sleeve_REGISTRATION.md), [postonly_fill](../research/data/abi/postonly_fill_REGISTRATION.md), [quantum_kernel](../research/data/abi/quantum_kernel_REGISTRATION.md), [trend_independent](../research/data/abi/trend_independent_REGISTRATION.md), [trend_voltarget_monthly](../research/data/abi/trend_voltarget_monthly_REGISTRATION.md). |

## Loaded by path

| Path | Why it is not in docs/ |
|---|---|
| [.claude/rules/](../.claude/rules/) | Path-scoped safety invariants: execution, derivatives, trend sleeve, backtest evidence, dashboard WebSocket |
| [.claude/skills/](../.claude/skills/) | `/audit`, `/bakeoff`, `/release` |
| [.github/PULL_REQUEST_TEMPLATE.md](../.github/PULL_REQUEST_TEMPLATE.md) | GitHub reads this path |

Parquet, sqlite, json, and session files are data or runtime state, not markdown to reorganize.
