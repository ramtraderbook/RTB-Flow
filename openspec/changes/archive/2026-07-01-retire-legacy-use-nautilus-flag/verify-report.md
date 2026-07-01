# Verification Report -- retire-legacy-use-nautilus-flag (PR1, backend slice)

Change: retire-legacy-use-nautilus-flag
Scope verified: PR1 (Tasks Phases 1-7, backend only). Phases 8-10 (frontend, PR2) are explicitly out of scope for this verification.
Branch: feat/retire-legacy-use-nautilus-backend (commits 622549c, db80dec), base master.
Mode: full artifacts (spec + design + tasks + apply-progress all present). Fresh-context adversarial review gate for a high-risk apply.

## Task Completeness (Phases 1-7)

| Phase | Status | Evidence |
|---|---|---|
| 1.1 engine_policy.py | done | file exists, pure, no route/worker imports |
| 2.1-2.6 route guard + flatten | done | guard calls + unconditional blocks confirmed by source read |
| 3.1-3.5 delete unreachable fallthroughs | done | _run_llm_in_background deleted (grep: 0 matches); AUTO/MANUAL legacy tails removed; byte-for-byte preservation confirmed |
| 4.1 worker D5 guard | done | placed after storage construction (line ~205), before engine build |
| 5.1-5.4 flip existing tests | done | all 4 target files pass |
| 6.1-6.2 new guard test | done | 6/6 tests pass |
| 7.1 full suite | done (with known pre-existing failures) | see below |
| 7.2 iterator test left as-is | done | annotation-only diff confirmed, not flipped |

All Phase 1-7 tasks are complete and verified against actual code, not just checked-off claims.

## Test Execution Evidence (scoped, this session)

pytest backend/tests/generator/test_legacy_engine_retired.py -v
  6 passed in 1.56s

pytest tests/test_nautilus_dispatch.py::test_dispatch_legacy_unchanged backend/tests/test_generator_nautilus_preflight.py backend/tests/generator/test_cribado_migration.py -v
  35 passed in 70.05s

Full-suite run (pytest backend/tests tests) was already executed during apply (876 passed, 1 skipped, 12 failed -- all 12 pre-existing, unrelated to this diff: 3 are a stale Nautilus indicator cache code_hash mismatch from an unrelated commit touching backend_nautilus/indicators/, confirmed identical on master; 9 are in unrelated files test_publisher_snapshot.py, test_prompt_builder_naming.py, test_ra01_observability.py, test_semantic_validator.py, test_strict_validator.py). Not re-run in full this session per orchestrator scope instruction -- this session independently re-confirmed the flipped/new tests are green.

## Guard Placement -- Adversarial Line-by-Line Check

Verified by direct source read, not by trusting apply-progress claims:

| Endpoint | Guard line | Precedes | Confirmed |
|---|---|---|---|
| start_run (AUTO) | 663 (_reject_legacy_engine_or_400), after 409 check (657-661) | _get_engine() (665), _current_run_id assignment (679), save_manual_run_config (740) | YES |
| run_manual (MANUAL) | 842, after 409 check (824-840) | _get_storage()/_get_engine() (844-845), save_manual_run_config (922), _current_run_id assignment (942) | YES |
| start_llm_run (LLM) | 1560, after 409 check (1541-1558) | _get_engine()/_get_storage() (1562-1563), save_llm_run (1654), merge_run_config_json (1656), _current_run_id assignment (1713) | YES |

No mutation-before-guard defect found in any of the three routes.

Worker D5 guard (backend/generator/worker.py:213-223): placed after storage is constructed via GeneratorStorage(db_wrapper) (line 205), before GeneratorEngine(...) construction (line 235) and run_llm(...) call (line 267). Calls storage.mark_run_failed(run_id, LEGACY_ENGINE_RETIRED_MSG) then returns -- confirmed engine.run_llm and GeneratorEngine(...) are never reached in that branch since the function returns before those lines execute. mark_run_failed confirmed to exist in backend/generator/storage.py:1441.

## New Guard Test Correctness (test_legacy_engine_retired.py)

Read in full -- not vacuous:
- (a) 3 tests assert resp.status_code == 400, message text present, subprocess.Popen NOT called, AND save_manual_run_config/save_llm_run NOT called (mock assertion, proves guard fires before mutation). Real assertions, not tautologies.
- (c) 2 parity tests assert resp.status_code == 200, correct mode field, and _launch_nautilus_worker called -- proves true/omitted still dispatches Nautilus unchanged.
- (b) 1 async test mocks _open_db, _fetch_run_row, GeneratorStorage, GeneratorEngine, seeds a config_json payload carrying use_nautilus: false, calls worker_mod._run(...), and asserts mark_run_failed awaited once with the correct run_id and message, AND engine_run_llm.assert_not_called() plus mock_engine_cls.assert_not_called(). This is a genuine round-trip test of the D5 branch, not a shallow check.

All 6 pass under real execution this session.
## Spec Compliance Matrix

| Spec scenario | Implementation | Test evidence | Status |
|---|---|---|---|
| Request body explicitly disables Nautilus -> 400, no run started | guard in all 3 routes before mutation | test_auto/run_manual/llm_runs_rejects_use_nautilus_false (PASS); test_dispatch_legacy_unchanged flipped (PASS) | COMPLIANT |
| Persisted config carries legacy flag -> same 400-equivalent rejection at run time | worker.py D5 guard | test_worker_marks_run_failed_when_saved_config_has_use_nautilus_false (PASS) | COMPLIANT |
| Nautilus dispatch unaffected (true/omitted) | byte-for-byte preserved Nautilus blocks | test_auto_run_true_still_spawns_nautilus_worker, test_run_manual_omitted_flag_still_spawns_nautilus_worker (PASS); pre-existing dispatch/parity tests unmodified and green per apply-progress | COMPLIANT |
| No frontend engine choice | NOT in scope for PR1 | N/A -- deferred to PR2 (Phases 8-10), correctly excluded from this verification | OUT OF SCOPE (correct) |
| Removed: Pinned-False In-Process LLM Legacy Path | _run_llm_in_background deleted entirely | grep confirms 0 remaining references | COMPLIANT |

## Scope Adherence

| Check | Result |
|---|---|
| No frontend files changed | CONFIRMED -- git diff --stat master -- frontend/ empty |
| worker_manual.py still exists (D2 deferred) | CONFIRMED -- file present |
| _run_in_background function definition retained | CONFIRMED -- generator_routes.py:576 |
| tests/test_llm_nautilus_dispatch.py iterator test left as-is | CONFIRMED -- diff is a docstring annotation only (+11/-1), assertions unchanged, not flipped |
| No stale Toggle-the-Nautilus-engine-OFF phrasing | CONFIRMED -- 0 matches |
| No remaining if body.use_nautilus conditionals | CONFIRMED -- 0 matches, all flattened |

## Design Coherence

Implementation matches design.md exactly on all points checked: shared engine_policy.py module (ADR-1), field-kept-value-rejected (ADR-2), D5 mark_run_failed parity (ADR-3), guard insertion points and preceding-mutation ordering (Section 2 table), deletion vs preservation boundaries (Section 3). No deviations found.

## Issues

CRITICAL: None.

WARNING: None specific to this PR diff. (Pre-existing unrelated test failures -- stale Nautilus indicator cache code_hash and 9 unrelated test files -- are environment/data staleness issues outside this PR diff; already confirmed identical on master by the orchestrator. Not blocking this PR, but flagging that they exist in CI and should be tracked separately so they do not get conflated with future regressions.)

SUGGESTION: None.

## Verdict

PASS -- PR1 (backend slice) is safe to merge to master.

Rationale: all Phase 1-7 tasks are complete and independently re-verified against source (not just trusted from apply-progress); guard placement precedes every DB/state mutation in all three routes and the worker D5 path; the new guard test suite is substantive (asserts non-mutation, not just status codes) and passes under real execution; byte-for-byte Nautilus preservation was independently spot-checked (guard insertion, unconditional-block flattening, no legacy if-conditional remnants); scope boundaries (frontend untouched, D2 deferred items left alone, iterator test left as-is) are all respected; the only test failures in the repo are pre-existing and confirmed unrelated to this diff.
