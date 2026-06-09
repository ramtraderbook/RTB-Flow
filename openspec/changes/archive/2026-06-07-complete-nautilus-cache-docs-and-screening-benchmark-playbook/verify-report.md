# Verify Report: Complete Nautilus Cache Docs and Screening Benchmark Playbook

**Change ID:** `complete-nautilus-cache-docs-and-screening-benchmark-playbook`  
**Phase:** SDD verify  
**Date:** 2026-06-07  
**Verifier:** delegated docs-only SDD verify slice C

## Status

**Overall verification status:** PASS with archive pending.  
**Documentation content status:** PASS.  
**Archive status:** pending `6.3`, which belongs to the archive/sync phase after verification. Optional `docs/INDICATOR_CACHE.md` banner tasks were explicitly reconciled as deferred by task `4.5.3`; root `.pi-sdd-*.txt` handoff files were removed from the workspace.

## Executive Summary

The docs-only Slice C implementation satisfies the core proposal/spec/design intent:

- Detailed benchmark command blocks are centralized in `docs/NAUTILUS_BACKTESTER_USAGE.md`.
- Cache-backed Nautilus runs are consistently classified as `SCREENING`.
- Fresh replay with no cache flags is consistently documented as the validation path.
- Nautilus-native cache and legacy bridge paths/sources are distinct.
- API/UI docs use explicit `cache_mode=none|nautilus_native|legacy`, and deprecated `use_indicator_cache=true` maps to the legacy bridge.
- `docs/MIGRACION_NAUTILUS.md` is prominently marked historical/superseded before stale content.
- `CLAUDE.md` is pointer-only for the screening benchmark playbook and does not duplicate the benchmark command matrix.
- No fixed speed/timing target remains as a normative requirement.

Primary risks are review workload and task/archive readiness, not doc content correctness.

## Structured Status and Action Context Findings

| Field | Finding |
|---|---|
| Active change | `complete-nautilus-cache-docs-and-screening-benchmark-playbook` from delegated structured status |
| Verify state | `ready` |
| Action context mode | `workspace-verify` |
| Workspace root | `C:/Users/ramir/Desktop/RTB-Flow-v1.0` |
| Write scope used | Only `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/verify-report.md` |
| Forbidden edits | No forbidden code/script/test/frontend/backend/data/result/log edits made by verify |
| Runtime commands | None run; no builds, tests, cache builders, backtests, or helper scripts run |
| Memory | Engram requested, but callable memory tools were not available; this OpenSpec report is the durable record |

## Changed File Scope

Command run:

```bash
git status --short && git diff --name-only
```

Observed tracked product diff:

```text
CLAUDE.md
docs/MIGRACION_NAUTILUS.md
docs/NAUTILUS_BACKTESTER_USAGE.md
docs/NAUTILUS_COMPLETION_PLAN.md
docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md
```

OpenSpec artifacts are present under:

```text
openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/
```

**Scope result:** PASS for tracked product diff: docs-only, no runtime/code/test/script files changed.

**Workspace hygiene warning:** root-level untracked `.pi-sdd-*.txt` handoff files are present outside docs/OpenSpec. Treat them as harness prompt artifacts and do not include them in the PR/archive package.

## Diff Workload / Review Boundary

Command run:

```bash
git diff --stat -- docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md CLAUDE.md openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook
```

Result:

```text
CLAUDE.md                                 |   5 +-
docs/MIGRACION_NAUTILUS.md                |  23 ++-
docs/NAUTILUS_BACKTESTER_USAGE.md         | 308 +++++++++++++++++++++---------
docs/NAUTILUS_COMPLETION_PLAN.md          |  17 +-
docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md |  48 +++--
5 files changed, 281 insertions(+), 120 deletions(-)
```

**Review workload finding:** WARNING. Tracked doc diff is 401 changed lines, slightly over the configured 400-line review budget. Tasks forecast allowed a possible expansion up to ~416 and explicitly recommended no chained PR; optional `docs/INDICATOR_CACHE.md` was deferred to control scope. Chained PR is not required, but reviewers should start with `docs/NAUTILUS_BACKTESTER_USAGE.md` and then review the four pointer/status docs.

## Spec Coverage

| Spec requirement | Result | Evidence |
|---|---|---|
| Documentation-only scope guard | PASS | Tracked product diff is docs-only; OpenSpec artifacts only under change root. |
| Source-of-truth usage guide | PASS | `docs/NAUTILUS_BACKTESTER_USAGE.md` lines 9-12 declare source-of-truth and cache invariant. |
| Cache modes and paths | PASS | Usage guide table covers `none`, `nautilus_native`, `legacy`, `data/nautilus_indicator_cache/btcusdt_precise`, and `data/indicator_cache/btcusdt_precise`. |
| SCREENING vs VALIDATED language | PASS | Cache runs in usage guide expected outputs use `result_class=SCREENING`; fresh replay uses `cache_source=none` and `VALIDATED` when gates pass. |
| Benchmark command coverage | PASS | Usage guide playbook includes fidelity gates, native cache dry-run/build/eval, legacy bridge eval, fresh compat/native replay, and determinism/parity gates. |
| API/UI cache-mode docs | PASS | Usage guide API/UI sections document `cache_mode=none|nautilus_native|legacy`, `cache_dir`, `cache_stats`, and deprecated boolean mapping. |
| Roadmap/completion status accuracy | PASS | Completion plan and roadmap mark native cache/API clarity done and preserve remaining blockers. |
| Migration doc historical treatment | PASS | Historical/superseded banner appears before operational content in `docs/MIGRACION_NAUTILUS.md`. |
| CLAUDE pointer-only rule | PASS | CLAUDE adds a short pointer/invariant only; no benchmark matrix copied. |
| Legacy Indicator Cache boundary | PASS with deferral | `docs/INDICATOR_CACHE.md` intentionally unchanged; this is allowed by spec and documented in apply-progress. |
| Review workload control | WARNING | Detailed commands centralized; actual tracked diff is just over 400 lines. |

## Required Check Results

1. **Changed files docs/OpenSpec only:** PASS for tracked product diff; WARNING for untracked `.pi-sdd-*.txt` handoff files outside docs/OpenSpec.
2. **Detailed benchmark command blocks centralized:** PASS. `scripts/run_fidelity_gates.py` and `scripts/build_cache_nautilus.py` command blocks appear only in `docs/NAUTILUS_BACKTESTER_USAGE.md`. Existing non-benchmark `run_backtest_nautilus.py` examples remain in historical/project docs with historical/pointer context.
3. **Cache-backed runs are SCREENING; fresh replay validation:** PASS.
4. **Native vs legacy paths/sources not conflated:** PASS.
5. **API/UI cache modes and deprecated boolean mapping:** PASS.
6. **Migration doc historical/superseded before stale content:** PASS.
7. **CLAUDE pointer-only:** PASS.
8. **No normative fixed speed/timing targets:** PASS. Remaining timing/performance mentions are historical observations or explicit “no speed target” language.
9. **Chained PR need:** WARNING only; not required by tasks forecast, but review budget is tight/slightly exceeded.
10. **Verify report written:** PASS; this file.

## Validation Commands and Results

Commands run exactly:

```bash
git status --short && git diff --name-only
```

```bash
git diff --stat -- docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md CLAUDE.md openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook
```

```bash
rg -n "SCREENING|VALIDATED|cache_source|cache_mode|nautilus_native|legacy_indicator_bridge" docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md CLAUDE.md
```

```bash
rg -n "Sin indicator cache|no indicator cache|silently fall back|forces fresh replay|<15 min|15-30s|speed target|~8\.2s|50k ticks" docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md docs/INDICATOR_CACHE.md
```

```bash
rg -n "scripts/run_fidelity_gates.py|scripts/build_cache_nautilus.py|scripts/run_backtest_nautilus.py" docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md CLAUDE.md docs/INDICATOR_CACHE.md
```

```bash
rg -n "result_class=VALIDATED|result_class=SCREENING|cache_source=none|cache_source=nautilus_native|cache_source=legacy_indicator_bridge|data/nautilus_indicator_cache/btcusdt_precise|data/indicator_cache/btcusdt_precise" docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md CLAUDE.md
```

```bash
fd -t f . openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook
```

```bash
rg -n -- "- \[ \]" openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/tasks.md
```

**Result summary:** rg/read checks support the docs contract. No runtime verification was run because the delegated action context forbids tests, builds, cache builders, backtests, and helper scripts for this docs-only verify slice.

## Strict TDD Compliance

Strict TDD is active in `openspec/config.yaml` and `apply-progress.md`. Project-local strict-TDD verify guidance was loaded from `.pi/gentle-ai/support/strict-tdd-verify.md`.

| Check | Result | Details |
|---|---|---|
| TDD evidence table present | PASS | `apply-progress.md` contains `## TDD Cycle Evidence`. |
| Test files cross-reference | N/A for docs-only | Rows explicitly list `N/A — docs acceptance checks`; no test files were created/modified. |
| GREEN confirmation | PASS for docs acceptance checks | Read/rg checks were rerun and reviewed. Pytest/runtime tests were intentionally skipped by actionContext. |
| Assertion quality audit | N/A | No changed/created test files; no assertions to audit. |
| Missing/incomplete evidence | PASS | Evidence is present and explains docs-only acceptance checks. |

**Strict TDD finding:** PASS for this docs-only slice under the parent-imposed no-runtime-tests constraint.

## Assertion Quality Findings

No changed/created test files were present, so assertion quality audit is not applicable. No tautologies, ghost loops, smoke-only tests, or implementation-detail CSS assertions were introduced by this docs-only change.

## Task Completion Status

Unchecked markers found in `tasks.md`:

```text
- [ ] 4.5.1 If projected diff remains safely under 400 changed lines, add a short banner clarifying this doc describes the legacy `backend/` Indicator Stream Cache and Generator workflow.
- [ ] 4.5.2 In that banner, point Nautilus-native cache readers to `docs/NAUTILUS_BACKTESTER_USAGE.md` and name the separate native cache path `data/nautilus_indicator_cache/btcusdt_precise`.
- [ ] 6.3 Archive/sync the OpenSpec change only after docs verification passes and any required review decision is resolved.
```

**Task checkbox result:** CRITICAL for archive readiness. Do not archive or report a clean PASS until the parent reconciles these unchecked markers. Notes:

- 4.5.1 and 4.5.2 are optional tasks whose deferral is documented by checked task 4.5.3 and in `apply-progress.md`; content verification still passes.
- 6.3 is expected to remain incomplete until verification and review decisions are resolved.

## Blockers

None for documentation verification.

Archive remains a separate next phase because task `6.3` is intentionally unchecked until archive/sync is performed. The previously observed root `.pi-sdd-*.txt` handoff files were removed from the workspace after verification.

## Risks and Next Steps

| Risk | Severity | Recommendation |
|---|---|---|
| Slight review budget overage | WARNING | Keep as single PR only if reviewer accepts 401 tracked changed lines; otherwise split the optional/follow-up docs cleanup. |
| Optional `docs/INDICATOR_CACHE.md` banner deferred | LOW | Track as follow-up if operators still confuse legacy cache docs with Nautilus-native cache. |
| Unchecked task markers | CRITICAL for archive | Parent should reconcile optional deferred tasks and complete/archive task 6.3 after review decision. |
| Engram persistence unavailable | LOW | Use this OpenSpec verify report as the durable record. |

## Final Recommendation

Proceed to parent review decision with **docs content PASS**. Optional `docs/INDICATOR_CACHE.md` work is explicitly deferred, root handoff files have been removed, and the only remaining unchecked task is archive/sync task `6.3`, which should be completed during the next SDD archive phase.
