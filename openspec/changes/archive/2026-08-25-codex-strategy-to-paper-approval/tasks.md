# Tasks: Codex Strategy to Paper Approval

## Review Workload Forecast
Estimate: 6,200�8,000 lines; delivery: auto-chain; chain: feature-branch-chain.
Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: feature-branch-chain
400-line budget risk: High

## Phase 1: Preserved and Superseded History
- [x] 1.1�10.2 Persistence, admission, SCREENING/Fresh, economics, checkpoints, safety, replay.
- [x] 17.1�28.1 Historical fallback/revised contracts, ordinals, identities, approvals, canonical brief, signal roles.
- [x] 11.1�16.4 **AUDITED COMPLETE THROUGH TERMINAL:** Campaign CAS, cached CRIBADO, Fresh witness/import, WFO, same-binding recovery, producer evidence, immutable reconciliation.
- [x] 11.1�16.4 **CANCELLED/SUPERSEDED POST-WFO:** sensitivity/scenarios/latency/OOS/final advancement/retry; compatibility-only.
- [x] 23.2, 28.2�30.2 **CANCELLED/SUPERSEDED:** fallback delivery, revised admission, max4 search, search verification.

## Phase 2: Evidence Classification and Atomic Terminal
- [x] 31.1 RED WU34 classification and binding hashes; 31.2 GREEN `backend_nautilus/approval/evidence_classifier.py`.
- [x] 32.1 RED WU35 atomic/idempotent/race/rollback tests; 32.2 GREEN terminal store and Campaign schema.

## Phase 3: Guards and Historical Reconciliation
- [x] 33.1 RED WU36 terminal refusal/receipt tests; 33.2 GREEN approval services, Campaign machine, CLI/coordinators.
- [x] 34.1 RED WU37 chronology/tamper/recovery tests; 34.2 GREEN `backend_nautilus/approval/terminal_history.py`.
- [x] 34.3�34.8 VERIFY/PRODUCTIVE/R2/R3/R4/R5 remediation: exact WFO reconstruction, atomic Campaign terminal composition, real gate authority, OOS audit, Ruff cleanup.

## Phase 4: Skill, Productive Audit, and Delivery
- [x] 35.1 RED WU38 skill/operator contract tests; 35.2 GREEN skill/docs/CLI schemas.
- [x] 36.1�36.2 Productive candidate audit and exhausted-DB reconciliation.
- [x] 36.3 JD Round 1: seven-day Fresh authority and durable DISPATCHING single-flight.
- [x] 36.4 JD Round 2: child identity binding, fail-closed pid-zero recovery, same live-run recovery.
- [x] 37.1 VERIFY WU40 focused suites, oracle, lint/typecheck, vertical matrix, SDD verify.
- [x] 37.2 Stage, commit, chain, integrate, archive, and clean safely.

## Phase 5: Audit Remediation (each RED precedes GREEN)
- [x] 38.1 RED `backend_nautilus/tests/test_strategy_approval_store.py::test_post_mint_same_binding_live_claim_observes_owner`; GREEN durable `strategy_approval_stage_runs` claims in `approval/store.py` and `paper_approval_driver.py`; concurrent same-binding RUNNING claims observe the owner; only an expired lease is atomically superseded.
- [x] 38.2 RED `backend_nautilus/tests/test_terminal_gate_verifier.py::test_source_stage_run_resolves_exact_complete_bound_row`; GREEN exact COMPLETE source-stage resolver in `terminal_gate_verifier.py`; operation, candidate, stage, plan/input, producer, artifact path, and SHA must all match.
- [x] 38.3 RED `backend_nautilus/tests/test_strategy_approval_cli.py::test_terminal_resume_returns_committed_receipt_without_second_advance`; GREEN terminal service/CLI receipt guard; resume returns immutable receipt without mutation.
