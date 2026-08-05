# Tasks: Campaign Governance Layer

## Review Workload Forecast

| Field | Value |
|---|---|
| Estimated changed lines (P1) | ~760 (2 chained slices, ~380 each) |
| Estimated changed lines (whole change P1-P5) | ~2300-2800 across ~7-8 slices |
| 400-line budget risk | Low per slice / High for P1 as one PR |
| Chained PRs recommended | Yes |
| Suggested split | PR 1a (persistence) -> PR 1b (machine), stacked to main |
| Delivery strategy | single-pr-default (400 lines/slice) |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: Low

### Suggested Work Units (P1)

| Unit | Goal | Likely PR | Focused test command | Runtime harness | Rollback boundary |
|---|---|---|---|---|---|
| 1a | Persistence foundation: contracts, states, errors, schema, store (CAS+WAL), db wiring | PR 1a | `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_states.py backend_nautilus/tests/test_campaign_store_cas.py -v` + `pytest backend/tests/test_campaign_schema_migration.py` | N/A — no CLI/live entrypoint until P4 driver; store invoked directly by tests | Delete `campaign/{contracts,states,errors,schema,store}.py` + revert additive block in `database.py` (~:275-285) + delete its 3 test files |
| 1b | Guard-ordered `machine.py` (transition/apply_gate_result/mint) | PR 1b (base=main, after 1a) | `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_machine_guards.py backend_nautilus/tests/test_campaign_reject_universal.py backend_nautilus/tests/test_campaign_transition_log_atomicity.py backend_nautilus/tests/test_campaign_determinism.py -v` | N/A — same reason as 1a | Delete `campaign/machine.py` + its 4 test files; PR 1a artifacts unaffected |

Repo rules: never build after changes; no `Co-Authored-By`; conventional commits only; keep tests with the behavior they verify (work-unit-commits skill).

## Phase 1: Foundation (THIS SESSION)

- [x] 1.1 `campaign/__init__.py` — empty, no re-exports.
- [x] 1.2 `campaign/states.py` — 18-state frozen enum + `TRANSITIONS` (16 chain + 16 universal-reject = 32 edges), stdlib-only. Spec: campaign-state-machine "Frozen State Table".
- [x] 1.3 `campaign/errors.py` — `CampaignNotFound, CandidateNotFound, IllegalTransition, GateOwnershipError, PreconditionFailed(+OwnerApprovalMissing, OosAlreadySpentError), StaleStateError, StoreBusyError` (G1-G6, D-2).
- [x] 1.4 `campaign/contracts.py` — stdlib-only `Verdict`, `GateResult` (frozen dataclass, D-5 shape), `GATE_TARGETS` map. Spec: campaign-gate-contract (shape only).
- [x] 1.5 `campaign/schema.py` — DDL for 5 tables (`campaigns`, `campaign_candidates`, `campaign_transitions`, `campaign_gate_results`, `campaign_oos_looks`) + empty `*_ADDED_COLUMNS` maps (D-6). Spec: campaign-persistence "Additive-Only".
- [x] 1.6 `campaign/store.py` — sync sqlite3, `_open_db()` mirrors `nautilus_batch_worker.py:53-55` (WAL + busy_timeout=10000), `ensure_schema()`, CAS UPDATE primitive, append-only transition-log insert, same transaction. Spec: campaign-persistence (dual-runtime, CAS, append-only).
- [ ] 1.7 `campaign/machine.py` — DEFERRED to PR 1b. `transition()` (G1-G6 order, scoped to `{GENERATED, CANDIDATE_REJECTED}`), `apply_gate_result()` (fused evidence insert+CAS+log), `mint()` (`OwnerApprovalMissing` guard + sha256 freeze). No clock/random imports; `ts_ms` required, non-defaulted. Spec: campaign-state-machine (all reqs) + campaign-gate-writeonce (fused entrypoint).
- [x] 1.8 `backend/storage/database.py` — add campaign DDL to `_create_tables()` statement list (pattern `:275-282`) + reconcile calls for the empty added-columns maps (pattern `:284-285`). Additive only. Also added `PRAGMA busy_timeout=10000;` to `connect()` (required by campaign-persistence "Both connection paths use WAL and a busy timeout" — the aiosqlite connection is shared by all tables). Spec: campaign-persistence "Single Shared Database".

## Phase 1: Tests

- [x] 1.9 `backend_nautilus/tests/test_campaign_states.py` — exactly 18 states, 32 edges, both terminals empty outbound, TRANSITIONS immutable, no clock/random source scan (structural, whole `campaign/` package at this slice).
- [ ] 1.10 `backend_nautilus/tests/test_campaign_machine_guards.py` — DEFERRED to PR 1b (needs `machine.py`). G1..G6 precedence per spec scenarios verbatim (unknown-campaign-wins, cross-campaign->CandidateNotFound never StaleStateError, illegal-edge-wins-over-ownership, gate-owned-refuses-generic even if preconditions/CAS would pass, precondition-wins-over-stale-CAS via `mint()`, stale-CAS-last).
- [ ] 1.11 `backend_nautilus/tests/test_campaign_reject_universal.py` — DEFERRED to PR 1b (needs `machine.py`). All 16 non-terminal states reach `CANDIDATE_REJECTED` via `transition()` (manual) and via `apply_gate_result()` FAIL (gate-initiated). NOTE: the states.py-only property ("every non-terminal state has a `CANDIDATE_REJECTED` edge in the frozen table") is already covered by 1.9's `test_every_non_terminal_state_can_reach_candidate_rejected`.
- [x] 1.12 `backend_nautilus/tests/test_campaign_store_cas.py` — real two-thread race of the CAS UPDATE under WAL on a temp file (exactly one winner, one `StaleStateError`, single `campaign_transitions` row — no partial write); ownership-mismatch (`campaign_id` doesn't match candidate's row) also raises `StaleStateError`; busy-timeout expiry (short `busy_timeout_ms` override + a blocking raw connection holding the write-lock) maps to `StoreBusyError`.
- [ ] 1.13 `backend_nautilus/tests/test_campaign_transition_log_atomicity.py` — DEFERRED to PR 1b (per Suggested Work Units table, this test targets `machine.py`'s fault-injection scenario). Note: `store.py`'s CAS primitive itself already performs the UPDATE+INSERT as one `BEGIN IMMEDIATE`/`COMMIT` transaction (design.md D-2) — exercised structurally by 1.12's race test (exactly one committed log row after the race).
- [ ] 1.14 `backend_nautilus/tests/test_campaign_determinism.py` — DEFERRED to PR 1b (needs `machine.py`'s scripted call sequence). The "no clock/random" structural scan itself is already covered for this slice's modules by 1.9.
- [x] 1.15 `backend/tests/test_campaign_schema_migration.py` — aiosqlite creates the 5 tables via `database.py::_create_tables()`; idempotent re-connect; pre-existing tables (`signal_history`, `backtest_runs`) untouched; aiosqlite-write/sqlite3-read round-trip identically; cross-runtime CAS race (aiosqlite writer vs. `CampaignStore` sqlite3 writer) resolves to exactly one winner.
- [x] 1.9b (added, not in original list) `backend_nautilus/tests/test_campaign_contracts_and_errors.py` — driving tests for `contracts.py` (task 1.4: `Verdict` 4 members, `GateResult` frozen, `GATE_TARGETS` 14 entries + immutable) and `errors.py` (task 1.3: common `CampaignError` base, `PreconditionFailed` subclass hierarchy) — strict-TDD requires a test for every production module in this slice.

## Phase 2 (DEFERRED): Strategy Authoring Front-End

- [ ] 2.1 `campaign/authoring.py` — `StrategyBrief` (symbol fail-closed, IS/OOS window validation), `create_campaign()` (echoes frozen windows), `approve_parameters()`.
- [ ] 2.2 `StaticValidationGate` wiring to existing `backend/signals/semantic_validator.py` (R01-R08+RA01).
- [ ] 2.3 `acceptance_examples.json` contract + reproduction check for `SEMANTIC_VERIFIED`.
- [ ] 2.4 `backend_nautilus/tests/test_campaign_authoring.py`.

## Phase 3 (DEFERRED): Read-Only Gates

- [ ] 3.1 `campaign/gates/{__init__,base}.py` — `Gate` protocol, discovery/content-bind (mirror `robustness_gate.py::check_robustness_receipt`).
- [ ] 3.2 `campaign/gates/backtest_gates.py` — SMOKE/CRIBADO/REPLAY/OOS, `metrics.json` parsing, ENGINE_ERROR rule.
- [ ] 3.3 `campaign/gates/analysis_gates.py` — WFO/SENSITIVITY (`SensitivityThresholds` fail-closed seam)/SCENARIOS/LATENCY.
- [ ] 3.4 `campaign/gates/live_gates.py` — `APPROVED_FOR_PAPER` (+ `GateContractNotDefined` seams for PAPER/TESTNET).
- [ ] 3.5 `store.py` OOS methods: `reveal_oos_window()` (insert-as-reveal), one-shot verdict bind, `assert_window_is_in_sample()`.
- [ ] 3.6 `backend_nautilus/tests/{test_campaign_gate_verdicts,test_campaign_oos_one_look}.py`.

## Phase 4 (DEFERRED): Driver

- [ ] 4.1 `campaign/driver.py` — `CampaignDriver` via existing `JobManager`/`resolve_nautilus_python()`, anti-`--use-nautilus-cache` guard reuse, `resume()`.
- [ ] 4.2 Driver tests (resumability, OOS never re-spent on restart).

## Phase 5 (DEFERRED): Reporting/API + Doc Fix

- [ ] 5.1 `campaign/reporting.py` — fail-closed read path (`ReportIntegrityError` on verdict mismatch), run report.
- [ ] 5.2 API surface for operator read (if required by spec at that time).
- [ ] 5.3 `CLAUDE.md` Paso 6 row correction (independent, shippable anytime).

## Test Commands

- P1 Nautilus suite: `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_*.py -v` (outside `pytest.ini` `testpaths = backend/tests` — must be invoked explicitly).
- P1 legacy suite: `pytest backend/tests/test_campaign_schema_migration.py` (inside default scope).
