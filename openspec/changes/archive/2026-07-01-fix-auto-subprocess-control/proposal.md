# Proposal: Fix AUTO-run subprocess control-plane

## Intent

After legacy-engine retirement (D2/D3), a Generator AUTO run is ALWAYS a Nautilus subprocess — the in-process `_run_in_background` path was deleted. The AUTO control-plane still assumes an in-process task, so it now lies or breaks. Judgment Day (R1+R2) confirmed a cluster of real, pre-existing bugs. Operators get idle status during active runs, frozen progress, and cannot stop AUTO runs. This is control-plane/lifecycle only — the Nautilus dispatch/fill path and promotion gates stay untouched (fidelity inviolable).

## Scope

### In Scope
- **#1 /status** reflects subprocess liveness (`_current_process.poll()` + `_current_run_id` + DB row) instead of `engine._current_run`.
- **#2 Progress WS** for AUTO surfaces the subprocess worker's DB-backed progress (align with the manual watcher path).
- **#3 stop_run reaches AUTO subprocess** — add `_current_process` to `start_run`'s `global` (currently local; `stop_run` sees `None`).
- **#4 Phantom run** — cleanup `_current_run_id`/`_current_process` on any failure after they are set (wrap `_launch_nautilus_worker`).
- **#5 worker.py D5 guard ordering** — build `GeneratorStorage` and run the legacy-guard reject before the `in_progress` status UPDATE.
- **#6 pause/resume for AUTO → HONEST REJECT** — return an explicit HTTP error (501, or 400 with clear message) stating pause/resume is unsupported for AUTO subprocess runs. Frontend hides/disables those controls for AUTO.
- Incorporate GLM's parked partial fixes for #3 and #5 (`git stash@{0}`, Engram `architecture/auto-subprocess-control-cluster` obs #2274) — recover via `git stash apply` on the change branch, review as part of this change.
- Tests for each fix.

### Out of Scope
- Real subprocess pause/resume signaling (DB-flag) — deferred by product decision.
- Nautilus dispatch/fill/execution path and SCREENING→VALIDATED gates — UNCHANGED.
- Indicator work (separate agent).

## Capabilities

### New Capabilities
- `generator-run-control`: liveness-based status, progress surfacing, stop, and honest-reject pause/resume for AUTO subprocess runs.

### Modified Capabilities
- `ui-operator-contract`: frontend hides/disables pause/resume for AUTO runs and surfaces the honest-reject error.

## Approach

Treat the subprocess (`_current_process`) + `_current_run_id` + DB row as the single source of truth for AUTO liveness, mirroring the already-correct MANUAL watcher (lines 872–921). Fix the `global` leak, add failure cleanup, reorder the worker guard, and convert pause/resume into an explicit unsupported-for-AUTO error. MANUAL/LLM pause/resume behavior: verify current path and keep unchanged unless it shares the same broken code.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend/api/generator_routes.py` | Modified | `start_run` global + cleanup, `stop_run`, `/status`, `pause_run`/`resume_run` honest-reject |
| `backend/generator/worker.py` | Modified | D5 guard ordering before `in_progress` UPDATE |
| `frontend/src/hooks/useGenerator.js`, `components/generator/ProgressPanel.jsx` | Modified | Hide/disable pause/resume for AUTO; handle reject error |
| `backend/tests/`, `frontend/src/.../*.test.jsx` | New | Coverage per fix |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Hot-file collision — another agent may touch adjacent `generator_routes.py` | Med | Coordinate; keep edits localized to control endpoints; rebase early |
| Blind-applying GLM stash re-introduces stale assumptions | Med | `git stash apply` then review each hunk against final code, do not blind-apply |
| Touching fidelity-critical dispatch by accident | Low | Edits confined to control-plane; no changes to fills/gates |

## Rollback Plan

Single cohesive PR; revert the merge commit. No data migration, no schema change — `_current_process` global and endpoint logic revert cleanly.

## Dependencies

- GLM parked work: `git stash@{0}` ("WIP on master: 3b86954") — apply on the change branch during sdd-apply.

## Cosmetic / Follow-up

- `mark_run_failed` sets status `'failed'` while `_mark_run_failed` helper (worker.py:120) uses `'error'`. Decision: normalize to `'error'` in this change if trivial, else note as separate follow-up. Recommend normalize (one-line, low risk).

## Review Workload Forecast

Estimated changed lines: backend control-plane ~120, frontend ~40, tests ~150 = **~300 lines**. Single cohesive PR; under the 400-line budget. Chained PRs NOT needed.

## Success Criteria

- [ ] `/status` returns `running` (not `idle`) for an active AUTO subprocess run.
- [ ] AUTO progress reaches the WS during the run.
- [ ] `POST /stop` terminates the AUTO subprocess.
- [ ] A failed `_launch_nautilus_worker` clears run state (no permanent 409).
- [ ] worker.py rejects persisted `use_nautilus=false` before the `in_progress` UPDATE.
- [ ] pause/resume on an AUTO run returns an explicit unsupported error; frontend hides the controls.
- [ ] Tests cover each fix; determinism/fidelity suites stay green.
