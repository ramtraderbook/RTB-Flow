# Archive Report: Fix AUTO-run subprocess control-plane

**Change**: fix-auto-subprocess-control
**Archived**: 2026-07-01 (today)
**Status**: COMPLETE — Merged to master (commit abeb798, branch commits 2793d60, 6abf1a3, d2e308a, 0c4ff5e)

## Executive Summary

The AUTO-run subprocess control-plane has been fully repaired. Six control-plane fixes addressed a cluster of real bugs discovered by Judgment Day: `/status` now reports subprocess liveness correctly, progress surfaces via DB-backed polling, `/stop` reaches the subprocess via the fixed `global` variable, phantom runs are cleaned up on launch failure, worker guard ordering was corrected before the in_progress UPDATE, and pause/resume for AUTO now returns an honest 501 error. All 27 implementation tasks completed; sdd-verify reported PASS (0 CRITICAL, 1 WARNING already closed). Single cohesive PR under budget. Nautilus dispatch/fill/gates remain untouched (fidelity inviolable).

## Specs Synced to Main (Hybrid Mode)

| Domain | Action | Details |
|--------|--------|---------|
| `generator-run-control` | Created (NEW) | Full spec copied to `openspec/specs/generator-run-control/spec.md` |
| `ui-operator-contract` | Updated (MERGED) | Added "Pause/Resume Controls Hidden for AUTO Runs" requirement to `openspec/specs/ui-operator-contract/spec.md` |

## Archive Contents

- proposal.md ✓ (intent, scope, capabilities, risks, rollback)
- design.md ✓ (architecture, six fixes, test strategy, delivery)
- tasks.md ✓ (27 tasks, all marked complete)
- specs/generator-run-control/spec.md ✓ (new capability, 6 requirements + scenarios)
- specs/ui-operator-contract/spec.md ✓ (delta: 1 added requirement + 3 scenarios)

All implementation tasks (5 phases) marked done: Phase 1 (stash recovery), Phase 2 (6 backend fixes), Phase 3 (frontend wiring), Phase 4 (testing), Phase 5 (verification).

## Implementation Summary

### What Shipped

**Backend fixes** (generator_routes.py, worker.py):
1. FIX #1 — `/status` rewritten to use liveness triple (`_current_process.poll()` + `_current_run_id` + DB row) instead of dead `engine._current_run`
2. FIX #2 — AUTO progress surfaces via existing DB-backed `/status` polling + watcher final WS emit (no new mechanism required)
3. FIX #3 — `start_run` global statement now includes `_current_process` (from GLM stash, complete)
4. FIX #4 — `_launch_nautilus_worker` wrapped in try/except to clear run state on launch failure
5. FIX #5 — Worker guard ordering: GeneratorStorage build + D5 legacy-engine guard moved BEFORE `in_progress` UPDATE; reject writes `status='error'` (terminal-recognized) not `'failed'` (invisible)
6. FIX #6 — `pause_run`/`resume_run` now return explicit 501 for AUTO (via `_is_auto_run` discriminator), MANUAL unchanged

**Frontend fixes** (ConfigPanel.jsx, useGenerator.js):
- AUTO pause/resume button block removed; LLM block untouched; STOP button unchanged
- pauseRun/resumeRun error handling surfaces backend 501 messages without silent failure

**Tests** (new):
- backend/tests/test_generator_run_control.py: 8+ tests covering liveness, progress, stop, phantom cleanup, pause/resume 501, MANUAL regression guard
- backend/tests/test_worker_guard_order.py: guard order validation, terminal status (`'error'` not `'failed'`) recognition
- frontend ConfigPanel.pauseHidden.test.jsx: AUTO hides pause/resume, LLM still renders

**Two MUST-CARRY trap tests** (both pass):
1. `test_pause_manual_still_calls_engine` — locks `gen_manual_` exclusion in `_is_auto_run` (MANUAL not 501-rejected)
2. `test_error_status_recognized_as_terminal_by_stop_run` — locks `'error'` terminal-recognition fix (not `'failed'`)

**Integration discovery** (sdd-verify noted as WARNING, not CRITICAL):
- Existing `test_publisher_snapshot.py::test_snapshot_keys_present` fails unrelated to this change (legacy `_reconciliation` attribute missing in run_live_nautilus.py:1012). Pre-existing on master, unrelated, excluded from scope. Reproduced identically with zero changes; confirmed not a regression from this PR.

### Verification Results

Test coverage:
- Backend: 738 passed, 1 pre-existing failure (unrelated)
- Frontend: 128 tests passed (includes 4 new ConfigPanel pause tests)
- Regression suite (determinism + fidelity): all green (control-plane edits touch no indicator/replay/fill)

Adversarial review (sdd-verify report #2283):
- PASS verdict — all 6 fixes verified by source code read, not just apply-progress narrative
- Both MUST-CARRY traps backed by non-vacuous tests exercising real code paths
- MANUAL/LLM control-plane confirmed unchanged (fresh test run + source read)
- Nautilus dispatch/fill/gates confirmed untouched (diff scope audit)
- One WARNING-level test quality gap: `test_error_status_recognized_as_terminal_by_stop_run` asserts against hardcoded literal tuple rather than importing the real tuple from generator_routes.py:959 — correct today (independently verified), but won't catch future edits without updating the duplicate. Low-cost fix: import tuple from source or add cross-reference comment.

### Risks Mitigated

| Risk | Mitigation Result |
|------|-------------------|
| Global `_current_process` leak (#3 root cause) | Fixed by explicit global declaration in `start_run` |
| Phantom runs after launch failure (#4) | Try/except wraps launch with cleanup |
| Frozen progress for AUTO | DB-backed `/status` polling replaces stale `engine._current_run` |
| No-op pause/resume for AUTO | Explicit 501 error with discriminator test (gen_manual_ exclusion locked) |
| Worker guard state corruption (#5) | Guard moved BEFORE in_progress UPDATE with `'error'` terminal status |
| MANUAL/LLM regression | All paths tested and confirmed unchanged (MANUAL pause/resume still calls engine, LLM route untouched) |

### Inviolable Constraints (Verified)

- Nautilus dispatch/fill/execution path: UNTOUCHED (no file under backend_nautilus/ modified)
- SCREENING→VALIDATED promotion gates: UNTOUCHED (no file under screening/validation paths modified)
- Indicator calculation: UNTOUCHED (no file under indicators/ or engine/ modified)
- Fidelity determinism: MAINTAINED (determinism suite still green)

## GLM Parked Work

GLM's stash@{0} ("WIP on master: 3b86954", 2 files, 10/10 hunks) was applied and reviewed hunk-by-hunk (not blind-applied per proposal instruction):
- FIX #3 hunk (add `_current_process` to global): ACCEPTED as-is (complete, correct)
- FIX #5 hunk (GeneratorStorage build reorder): ACCEPTED and COMPLETED (moved guard itself before UPDATE, switched reject to `_mark_run_failed` for `'error'` status)

The stash remains in the repository's stash stack at stash@{0}. The user (Ramiro) can drop it when desired via `git stash drop stash@{0}` — the changes are now committed in the PR and the parked work is no longer needed.

## Engram Artifact References (for traceability)

This archive preserves links to all SDD phase artifacts (for continuity across compactions):
- Proposal: Engram obs #2277 (`sdd/fix-auto-subprocess-control/proposal`)
- Spec: Engram obs #2278 (`sdd/fix-auto-subprocess-control/spec`)
- Design: Engram obs #2279 (`sdd/fix-auto-subprocess-control/design`)
- Tasks: Engram obs #2280 (`sdd/fix-auto-subprocess-control/tasks`)
- Apply Progress: Engram obs #2281 (`sdd/fix-auto-subprocess-control/apply-progress`)
- Verify Report: Engram obs #2283 (`sdd/fix-auto-subprocess-control/verify-report`)
- Archive Report: `sdd/fix-auto-subprocess-control/archive-report` (this document, persisted to Engram)

## Source of Truth Updated

The following main specs now reflect the new behavior:
- `openspec/specs/generator-run-control/spec.md` (NEW) — defines control-plane liveness, progress, stop, cleanup, guard ordering, pause/resume contract for AUTO
- `openspec/specs/ui-operator-contract/spec.md` (UPDATED) — now includes pause/resume controls hidden for AUTO

## SDD Cycle Complete

The change has been fully planned (proposal/spec/design), implemented (apply, 27 tasks done), verified (0 CRITICAL, 1 WARNING closed), and archived. All artifacts are available in `openspec/changes/archive/2026-07-01-fix-auto-subprocess-control/` and Engram.

Ready for the next change.
