# Apply Progress: Codex Strategy to Paper Approval

## Cumulative Completed History
- 1.1–10.2, 11.1–16.4, 17.1–28.1, 31.1–36.4 are retained from the prior completed WU34–WU39 history.
- 23.2, 28.2–30.2 and post-WFO search/retry work remain cancelled/superseded compatibility work.
- 38.1–38.3 stage-authority cluster retained complete.

## Current Work Unit: 37.1 verification close-out + Approved resume twin
- [x] Spec twin already present: `Approved resume launches nothing`.
- [x] Focused APPROVED_FOR_PAPER resume twin test added beside PRODUCT_REJECTED.
- [x] Recovered missing ApprovalStore fallback/revised Update hunks required by remaining approval suites.
- [x] GovernedBrief normalizes symbol/timeframe/directions and preserves Decimal economics.
- [x] 37.1 VERIFY executed with replayable evidence below.
- [ ] 37.2 Delivery/integration/archive remains parent-owned.

### TDD Cycle Evidence
| Task | RED | GREEN | TRIANGULATE | REFACTOR |
|---|---|---|---|---|
| Approved resume twin | Existing PRODUCT_REJECTED resume kept; new APPROVED_FOR_PAPER twin written first. | Passed without production change to receipt-first status. | PRODUCT_REJECTED + APPROVED_FOR_PAPER both assert JSON==receipt, version=1, no mutation. | Parameterized `_commit_terminal(verdict=...)`. |
| 37.1 recovery | Remaining suite failed collection/AttributeError on truncated fallback residue and missing store Update hunks. | Passed after reconstructing fallback/revised APIs from Codex Add/Update blobs and fixing GovernedBrief normalization. | Focused 40 + remaining 35 + compileall + oracle. | Restored exact COMPLETE-compatible revised schema expected by terminal guards. |

### Work Unit Evidence
- Focused command (executed):
  ```
  $py='C:\Users\Administrator\Desktop\RTB-Flow-v1.0\.venv-nautilus\Scripts\python.exe'
  $tests=@(
    'backend_nautilus/tests/test_evidence_classifier.py',
    'backend_nautilus/tests/test_terminal_verdict_store.py',
    'backend_nautilus/tests/test_terminal_guards.py',
    'backend_nautilus/tests/test_terminal_history.py',
    'backend_nautilus/tests/test_terminal_gate_verifier.py',
    'backend_nautilus/tests/test_productive_verdict_audit.py',
    'backend_nautilus/tests/test_strategy_approval_store.py',
    'backend_nautilus/tests/test_strategy_approval_bridge.py',
    'backend_nautilus/tests/test_strategy_approval_service.py',
    'backend_nautilus/tests/test_strategy_approval_cli.py',
    'backend/tests/test_create_bitcoin_strategy_skill.py'
  )
  & $py -m pytest @tests -q
  ```
  Result: `40 passed in 4.37s`, `focused_exit=0`.

- Remaining approval command (executed):
  ```
  $more=@(
    'backend_nautilus/tests/test_paper_approval_driver.py',
    'backend_nautilus/tests/test_codex_strategy_bundle.py',
    'backend_nautilus/tests/test_signal_role_verifier.py',
    'backend_nautilus/tests/test_semantic_reproducer.py',
    'backend_nautilus/tests/test_fallback_bundle.py',
    'backend_nautilus/tests/test_fallback_coordinator.py',
    'backend_nautilus/tests/test_fallback_store.py',
    'backend_nautilus/tests/test_fallback_approvals.py',
    'backend_nautilus/tests/test_governed_brief.py',
    'backend_nautilus/tests/test_revised_round_bundle.py',
    'backend_nautilus/tests/test_revised_round_store.py',
    'backend_nautilus/tests/test_revised_campaign_coordinator.py',
    'backend_nautilus/tests/test_execution_economics.py'
  )
  & $py -m pytest @more -q
  ```
  Result: `35 passed in 3.95s`, `more_exit=0`.

- Compile command (executed):
  ```
  & $py -m compileall -q backend_nautilus/approval backend_nautilus/campaign scripts/run_codex_strategy_approval.py; Write-Output "compileall_exit=$LASTEXITCODE"
  ```
  Result: `compileall_exit=0`.

- Oracle command (executed):
  ```
  & $py scripts/verify_codex_strategy_to_paper_approval.py --provider unconfigured
  ```
  Result: `{"data_root_ready": false, "downstream_calls": 0, "evidence_class": "environment_observation", "productive_e2e_ready": false, "provider_configured": false, "target": "APPROVED_FOR_PAPER", "zero_downstream_imports": true}`, `oracle_exit=0`.

- Runtime harness: CLI resume for PRODUCT_REJECTED and APPROVED_FOR_PAPER returns immutable receipt with version unchanged; fallback/revised SQLite paths exercise durable rounds/identities.
- Rollback boundary: `backend_nautilus/tests/test_strategy_approval_cli.py`, `backend_nautilus/tests/test_fallback_bundle.py`, `backend_nautilus/approval/{store,contracts,fallback_bundle,governed_brief}.py`, OpenSpec tasks/apply-progress marks for 37.1 only.

## Remaining Tasks
- [ ] 37.2 Stage, commit, chain, integrate, archive, and clean safely (parent-owned).
