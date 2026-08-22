# Archive Report: P0-5 Screening-Bounded Generator Milestone

**Change**: `p0-5-screening-milestone`
**Archived**: 2026-08-22
**Archived to**: `openspec/changes/archive/2026-08-22-p0-5-screening-milestone/`
**Status**: Closed — implemented, verified PASS, Judgment Day APPROVED (1 unconfirmed suspect), archived
**Artifact store**: openspec + Engram upsert for archive-report (hybrid)

## Review gate

receipt-driven development off; user-authorized archive after verify PASS and Judgment Day APPROVED with 1 unconfirmed suspect.

- Structured status had no `reviewReceipt` and empty `blockedReasons`.
- Global review mode is OFF. Archive was **not** blocked on missing `reviewGate.result: allow`.
- Engram search for `sdd/p0-5-screening-milestone/review` returned no transaction/ledger/receipt/gate-context topics.

## Verification

| Field | Value |
|-------|-------|
| Verdict | PASS |
| Tasks | 17/17 complete |
| CRITICAL | 0 |
| WARNING | 0 |
| Requirements | 10/10 |
| Scenarios | 16/16 |
| Focused pytest | 107 passed |
| Vitest | 8 passed |
| py_compile / tsc | exit 0 |
| Evidence revision | `sha256:348c78cc0fbc1eddd5d41883255aa76cd953ee5bfcd6cbe1bfae87ea1aa6b15f` |

Isolated productive evidence (consumed, not re-run): `artifacts/p0-5-provider-free/20260822-065145` — durable `VALIDATED` candidate `candidate_957afe4ac90147c99850f25ec004ba44`, receipt `c3fceb4fe7a89dfe07466c93983e76e42e35c39f44d207765b018a1d93a75a88`, Fresh PID 54196==54196, 7 days / 260 trades, `parity_report.status=warning` kept `result_class=VALIDATED`, `provider_calls=0`, `downstream_calls=0`.

Judgment Day on frozen delta `sha256:6c4ac6368b7186a22857f5385cfe085f67cf15125b2348c1c9f6b6c0e4fb3977`: Judge A reported one unconfirmed suspect (warning allowlist also keeps VALIDATED when trade_count/win_rate structural checks fail because `_compare_parity_metrics` never emits `error`); Judge B reported no findings. Not dual-confirmed; no fix round.

## Specs synced

| Domain | Action | Details |
|--------|--------|---------|
| `generator-screening-milestone` | Created | 9 ADDED requirements copied as the new main spec (`openspec/specs/generator-screening-milestone/spec.md`) |
| `nautilus-generator-screening` | Updated | 1 MODIFIED requirement (`Batch Evaluation and Metric-Key Parity`); 0 removed; remaining requirements preserved |

The MODIFIED requirement replaces FitnessEvaluator financial ranking as the authoritative eligibility/order key with screening-safe evidence (signal evidence, cleanliness, coverage, diversity, stable identity). Financial estimates MAY remain non-authoritative evidence. Adjacent historical FitnessEvaluator wording in other `nautilus-generator-screening` requirements was preserved because it was outside this delta.

The merge is not destructive (one requirement replacement + one new domain). `openspec/config.yaml` `rules.archive` warning for destructive deltas does not apply.

## Archive contents

- proposal.md
- exploration.md
- design.md
- specs/generator-screening-milestone/spec.md
- specs/nautilus-generator-screening/spec.md
- tasks.md (17/17 `[x]`)
- apply-progress.md
- verify-report.md
- archive-report.md

## Engram observation IDs (traceability)

| Artifact | Observation ID | Topic / title |
|----------|----------------|---------------|
| proposal | #4766 | `sdd/p0-5-screening-milestone/proposal` |
| spec | #4768 | `sdd/p0-5-screening-milestone/spec` |
| design | #4769 | `sdd/p0-5-screening-milestone/design` |
| tasks | #4771 | `sdd/p0-5-screening-milestone/tasks` |
| verify-report | #5388 | topic `sdd/p0-5-screening-milestone/verify-report` (title: P0-5 verify PASS and Judgment Day suspect-only) |
| review/{transaction,ledger,receipt,gate-context} | none | not persisted; review mode off |
| archive-report | (this upsert) | `sdd/p0-5-screening-milestone/archive-report` |

Project: `rtb-flow-v1.0`

## Task completion gate

Archived `tasks.md` and Engram #4771 both show all 17 implementation tasks `[x]`. No stale-checkbox reconciliation was required.

## Source of truth updated

- `openspec/specs/generator-screening-milestone/spec.md`
- `openspec/specs/nautilus-generator-screening/spec.md`

## Honest caveats

- Archive did not git commit, push, or merge.
- Campaign / Paper / Testnet / Mainnet were not touched.
- `artifacts/` was not mutated.
- Review receipt is absent by policy (review mode off), not because a receipt was rejected.
- Historical `nautilus-generator-screening` text still mentions FitnessEvaluator in LLM-iterator/feedback requirements; that is pre-existing out-of-delta wording, not a silent rollback of the new ranking contract.
- Active folder `openspec/changes/p0-5-screening-milestone/` was copied into archive because this executor session had no shell/move primitive. The parent should `Move-Item`/`Remove-Item` the leftover active folder if it still exists after this copy so the change is not listed as active.
