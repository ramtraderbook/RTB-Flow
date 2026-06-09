# Apply Progress: Complete Nautilus Cache Docs and Screening Benchmark Playbook

**Change ID:** `complete-nautilus-cache-docs-and-screening-benchmark-playbook`  
**Slice:** C — docs-only apply  
**Updated:** 2026-06-07

## Structured Status Consumed

- `active_change`: `complete-nautilus-cache-docs-and-screening-benchmark-playbook`
- `applyState`: `ready`
- `artifact_store`: `openspec+engram-requested`
- `actionContext.mode`: `workspace-edit`
- `workspace_root`: `C:/Users/ramir/Desktop/RTB-Flow-v1.0`
- Allowed edit roots were restricted to Nautilus docs, `CLAUDE.md`, and this OpenSpec change.
- Warnings consumed:
  - Strict docs-only slice.
  - No code, scripts, tests, API/UI/runtime/cache internals.
  - No builds, runtime tests, cache builders, or backtests.

## Completed Tasks and Persisted Checkbox Updates

Persisted checklist updates were made in `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/tasks.md` for:

- Scope/spec/design preparation: 1.1–1.3, 2.1–2.3, 3.1–3.3.
- Usage guide playbook: 4.1.1–4.1.11.
- Completion plan status refresh: 4.2.1–4.2.4.
- Roadmap refresh: 4.3.1–4.3.5.
- Migration doc historical treatment: 4.4.1–4.4.4.
- Optional cache banner decision: 4.5.3 checked because the optional `docs/INDICATOR_CACHE.md` banner was deferred when the docs diff reached the review budget.
- `CLAUDE.md` pointer-only update: 4.6.1–4.6.3.
- Read/rg verification: 5.1–5.7.
- OpenSpec progress summary and memory-unavailable handling: 6.1–6.2, 6.4.

## Files Changed

- `docs/NAUTILUS_BACKTESTER_USAGE.md`
- `docs/NAUTILUS_COMPLETION_PLAN.md`
- `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
- `docs/MIGRACION_NAUTILUS.md`
- `CLAUDE.md`
- `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/tasks.md`
- `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/apply-progress.md`

`docs/INDICATOR_CACHE.md` was intentionally left unchanged after deferring the optional banner.

## Verification Evidence

No builds, runtime tests, cache builders, backtests, or frontend commands were run.

Read/rg-only verification commands run:

```bash
git diff --name-only
rg -n "SCREENING|VALIDATED|cache_source|cache_mode|nautilus_native|legacy_indicator_bridge" docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md CLAUDE.md
rg -n "Sin indicator cache|no indicator cache|silently fall back|forces fresh replay|<15 min|15-30s|speed target|~8\.2s|50k ticks" docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md docs/INDICATOR_CACHE.md
rg -n "scripts/run_fidelity_gates.py|scripts/build_cache_nautilus.py|scripts/run_backtest_nautilus.py" docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md CLAUDE.md docs/INDICATOR_CACHE.md
```

Results reviewed:

- Changed files are docs/OpenSpec only.
- Required cache trust terms appear in the usage guide and status docs.
- Stale-claim hits are negative or superseded context (`does not silently fall back`, `No speed target`, historical cache note).
- Detailed benchmark-only commands (`run_fidelity_gates.py`, `build_cache_nautilus.py`) are centralized in `docs/NAUTILUS_BACKTESTER_USAGE.md`.
- Existing non-benchmark `run_backtest_nautilus.py` examples remain in historical/project docs, guarded by historical/pointer notes.

## TDD Cycle Evidence

Strict TDD was active by OpenSpec config. Because this was a docs-only slice and tests/scripts were forbidden, the RED/GREEN cycle used documentation acceptance checks (`rg` + manual read) rather than adding test files.

| Task | Test File | Layer | Safety Net | RED | GREEN | TRIANGULATE | REFACTOR |
|------|-----------|-------|------------|-----|-------|-------------|----------|
| 4.1 usage playbook | N/A — docs acceptance checks | Docs acceptance | ✅ RED rg showed missing `cache_mode`/playbook coverage and stale fallback/timing language | ✅ `rg` baseline captured missing terms/stale hits | ✅ Required `SCREENING`, `cache_mode`, cache source, command metadata present | ✅ Stale-claim and command-centralization rg checks added | ✅ Removed `ls` doc command and deferred optional banner |
| 4.2 completion plan | N/A — docs acceptance checks | Docs acceptance | ✅ Read current status table before edit | ✅ Missing Slice A/B done-status rows identified | ✅ Strict native cache and API/UI `cache_mode` status present | ✅ Remaining blockers verified by read | ➖ None needed |
| 4.3 roadmap | N/A — docs acceptance checks | Docs acceptance | ✅ Read current roadmap before edit | ✅ `<15 min` and ambiguous cache consolidation status found | ✅ Completed vs pending Phase 3 rows present; no fixed speed target remains | ✅ Stale speed rg reviewed after edit | ✅ Reworded timing-oriented blocker/status lines |
| 4.4 migration doc | N/A — docs acceptance checks | Docs acceptance | ✅ Read migration doc before edit | ✅ `Sin indicator cache` stale claim found | ✅ Historical/superseded banner and stale bullet annotation present | ✅ Stale-claim rg reviewed for historical context | ➖ None needed |
| 4.6 CLAUDE pointer | N/A — docs acceptance checks | Docs acceptance | ✅ Read project guidance before edit | ✅ No screening playbook pointer present | ✅ Pointer-only invariant added; no benchmark matrix duplicated | ✅ Command-centralization rg reviewed | ➖ None needed |

## Deviations from Design

- Optional `docs/INDICATOR_CACHE.md` legacy/Nautilus banner was deferred because the docs diff reached the 400-line review budget before OpenSpec checkbox/progress updates.
- Existing historical/non-benchmark Nautilus command examples outside the usage guide were not removed; instead `docs/MIGRACION_NAUTILUS.md` was marked historical/superseded and `CLAUDE.md` points to the usage guide for current operation.

## Review Workload / PR Boundary

- Delivery path: single PR per tasks forecast (`Decision needed before apply: No`, `Chained PRs recommended: No`, budget risk Medium).
- Budget note: the documentation diff reached the configured 400-line budget, so the optional `docs/INDICATOR_CACHE.md` banner was deferred. OpenSpec checkbox/progress updates add required SDD bookkeeping lines; reviewers should prioritize the five touched operator docs first.

## Remaining Tasks

Unchecked tasks remaining in `tasks.md`:

```text
- [ ] 4.5.1 If projected diff remains safely under 400 changed lines, add a short banner clarifying this doc describes the legacy `backend/` Indicator Stream Cache and Generator workflow.
- [ ] 4.5.2 In that banner, point Nautilus-native cache readers to `docs/NAUTILUS_BACKTESTER_USAGE.md` and name the separate native cache path `data/nautilus_indicator_cache/btcusdt_precise`.
- [ ] 6.3 Archive/sync the OpenSpec change only after docs verification passes and any required review decision is resolved.
```

## Memory Persistence

Callable Engram memory tools were not available in this session, so no Engram observation was saved. OpenSpec artifacts are the durable record for this apply slice.
