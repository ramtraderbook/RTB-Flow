# Tasks: P0-5 Screening-Bounded Generator Milestone

## Review Workload Forecast
Estimated changed lines: 2,800–3,600; 400-line budget risk: High; Chained PRs recommended: Yes.
Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: feature-branch-chain
400-line budget risk: High
Delivery: auto-chain; PR1 targets tracker, each child targets predecessor; rebase polluted diffs.

## Suggested Work Units
| Unit | Goal / focused RED?GREEN command | Runtime scenario | Rollback |
|---|---|---|---|
|1|Admission/storage; `pytest backend/tests/generator/test_p0_5_admission_storage.py -q`|two processes, same key, different executable config|storage/assembler|
|2|Screening; `pytest backend/tests/generator/test_p0_5_screening.py -q`|real-cache Cribado|priority/iterator/worker|
|3|Fresh artifacts; `$NAUTILUS_PYTHON -m pytest backend_nautilus/tests/test_p0_5_fresh_artifacts.py -q`|aggTrades replay|artifact routes|
|4|Coordinator; `pytest backend/tests/generator/test_p0_5_coordinator.py -q`|restart mid-attempt|coordinator|
|5|API/CLI; `pytest backend/tests/generator/test_p0_5_api.py -q`|start?terminal polling|routes/main/CLI|
|6|UI; `cd frontend; npm test -- GeneratorPage useGenerator`|browser observe-only lifecycle|frontend generator|
|7|Vertical proof; `python scripts/verify_p0_5_screening_milestone.py --provider configured --data-root <real>`|real evidence|harness only|

## Phase 1: Existing Foundation
- [x] 1.1 RED admission storage (ownership, atomicity, v13, units, legacy); GREEN/REFACTOR `backend/generator/{request_assembler,strategy_intent,storage}.py`.
- [x] 1.2 RED screening/worker (finance exclusion, ties, diversity, restart, semantics, distinct YAML); GREEN/REFACTOR priority/iterator/worker.
## Phase 2: Existing Fresh Boundary
- [x] 2.1 RED artifact traversal, metacharacters, PID, symlink, partial/tamper; GREEN `backend_nautilus/api/{fresh_run_artifacts,backtest_routes}.py`.
- [x] 2.2 RED exact identity/YAML/window/economics/execution/planner/fidelity/unit mismatch; GREEN disk verifier/receipt.
## Phase 3: Existing Coordinator
- [x] 3.1 RED leases/CAS/restart/retry/sequence/first VALIDATED/exhaustion/no downstream; GREEN coordinator.
- [x] 3.2 RED API admission/status/forbidden/recovery/legacy isolation; GREEN routes/main/observing CLI.
## Phase 4: Existing UI/Proof
- [x] 4.1 RED/GREEN/REFACTOR `frontend/src/{hooks/useGenerator.ts,components/generator/*}`: persisted lifecycle, no client orchestration/financial sort.
- [x] 4.2 Add `scripts/verify_p0_5_screening_milestone.py` for matrix/evidence/hashes/zero calls.
- [x] 4.3 Run focused pytest/Vitest, lint, typecheck, and real harness; record evidence/rollback. Isolated provider-free Codex vertical under `artifacts/p0-5-provider-free/20260822-065145` produced a durable VALIDATED candidate: PID-consistent Fresh (`54196==54196`), 7 real days, 260 trades, `parity_report.status=warning` kept `result_class=VALIDATED`, `provider_calls=0`, `downstream_calls=0`.
## Phase 5: Audit Remediation (each RED precedes GREEN)
- [x] 5.1 RED `backend/tests/generator/test_p0_5_admission_storage.py::test_cross_process_executable_identity_conflict`; GREEN `backend/generator/storage.py`; `pytest ... -q` with concurrent processes; rollback storage identity check.
- [x] 5.2 RED `backend/tests/generator/test_p0_5_coordinator.py::test_coordinator_requires_two_distinct_durable_yamls_before_screening`; GREEN `backend/generator/milestone_coordinator.py,backend/generator/llm_designer/iterator.py,backend/generator/storage.py`; `pytest backend/tests/generator/test_p0_5_coordinator.py -q` at transition boundary; rollback candidate-count gate.
- [x] 5.3 RED `backend/tests/generator/test_p0_5_api.py::test_validated_export_rejects_mutated_raw_hash` + `backend/tests/generator/test_p0_5_api.py::test_request_delete_preserves_validated_export_binding`; GREEN `backend/generator/storage.py,backend/api/generator_routes.py`; `pytest backend/tests/generator/test_p0_5_api.py -q` mutate/export/delete; rollback hash/delete guards.
- [x] 5.4 RED `backend/tests/generator/test_p0_5_coordinator.py::test_live_pending_reconcile`; GREEN `backend/generator/{milestone_coordinator,milestone_runtime}.py,backend_nautilus/api/fresh_run_artifacts.py`; `pytest ... -q` live?terminal restart; rollback reconciliation.
- [x] 5.5 RED `backend/tests/generator/test_p0_5_api.py::test_server_owned_progress_pure_get` + `frontend/src/hooks/useGeneratorProgressSync.test.ts::test_projects_persisted_milestone`; GREEN `backend/api/generator_routes.py,backend/main.py,frontend/src/hooks/useGenerator.ts,frontend/src/components/generator/*`; `pytest backend/tests/generator/test_p0_5_api.py -q; cd frontend; npm test -- useGeneratorProgressSync`; GET-only polling; rollback client projection.
- [x] 5.6 RED `backend_nautilus/tests/test_run_backtest_nautilus_native_metrics.py::test_fidelity_summary_rejects_future_or_unmatched_environment`; GREEN `scripts/run_backtest_nautilus.py`; `pytest backend_nautilus/tests/test_run_backtest_nautilus_native_metrics.py -q`; reject future/mismatched environment/time; rollback fidelity gate.
- [x] 5.7 RED `backend_nautilus/tests/test_price_evidence.py::test_exact_seven_day_price_coverage` + `backend_nautilus/tests/test_p0_5_fresh_artifacts.py::test_reverify_metrics_dates_and_hashes`; GREEN `backend_nautilus/data/price_evidence.py,backend_nautilus/api/fresh_run_artifacts.py,scripts/run_backtest_nautilus.py`; `pytest backend_nautilus/tests/test_price_evidence.py backend_nautilus/tests/test_p0_5_fresh_artifacts.py -q`; exact replay/metrics/price coverage; rollback verifier. Windows venv launcher PID recovery now trusts child self-binding and an already-known active process may recover a still-unbound manifest without respawn.
- [x] 5.8 RED `backend_nautilus/tests/test_run_backtest_nautilus_native_metrics.py::test_zero_trade_parity_is_not_vacuous` + `backend_nautilus/tests/test_run_backtest_nautilus_native_metrics.py::test_baseline_infrastructure_failure_is_blocked_not_candidate_rejection`; GREEN `scripts/run_backtest_nautilus.py,backend/generator/milestone_coordinator.py`; `pytest backend_nautilus/tests/test_run_backtest_nautilus_native_metrics.py -q`; zero-trade/baseline parity; rollback classification mapping.
