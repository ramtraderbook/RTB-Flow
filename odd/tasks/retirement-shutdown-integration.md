# Retirement + cooperative shutdown integration — isolated candidate

Workspace: `C:/Users/Administrator/Desktop/RTB-Flow-retirement-shutdown-integration`; branch `feat/retirement-shutdown-integration` based on exact retirement tip `099b695ab56742f3313a4f33673266af2e4d6e01`. Merge exact cooperative tip `c95e96bb9e72bc967352db2383356f27e431fabc` here only. Shared base: `822f91e94aad84b57356ddda169e6b714a3fea42`. Diff path sets are disjoint (46 retirement, 15 shutdown); this does not establish runtime compatibility.

## Safety

Never modify `master`, original candidate branches, active processes/services, Hermes, or real datasets/databases. RDD stays disabled. No build, push, master merge, installation or real stop. All tests use synthetic processes on ephemeral loopback ports and disposable data under temporary paths; no live PID/port, real root `rtbflow.db`, market data, cache, or default project DB as test input. If isolation cannot be proven, skip and report instead of guessing.

## Tasks

- [x] INT-01: Read-only identity and scope check: clean original branches, base `822f91e`, changed paths disjoint, root `rtbflow.db` exists as metadata only; new worktree created from `099b695`. Evidence: current session readback; integration commit pending.
- [x] INT-02: Merged exact `c95e96bb9e72bc967352db2383356f27e431fabc` into this branch only with conventional no-ff merge `095bc2113c59b653b9a9b36e4e9beafa7f286c33`; parents `099b695ab56742f3313a4f33673266af2e4d6e01` and `c95e96bb9e72bc967352db2383356f27e431fabc`, no file conflicts.
- [x] INT-03: Corrected prospective runbook inventory (root `rtbflow.db` resolved from the actually active runtime, `data/depth_history.db`, HF/L2/liquidation Parquet trees), consistent SQLite backups and manual exact-PID one-time old-process risk exception, with separate rollback approval and no automatic force fallback. Document-only unit `0fad2400830dda40e7a6acf63cceab6456645d2e` committed after source-path readback; no live DB inspected.
- [x] INT-04: Ran the independently audited isolated regression matrix with dummy credentials, no bytecode/cache, and no production data, PID or port probes: **373 passed, 0 failed, 0 skipped among executed tests** (matrix below). No new failure or baseline/environmental pytest failure observed. One shell quoting `SyntaxError` occurred before pytest started in the root-test launch and was corrected; it is not a test result. Broad scopes and five unsafe supervisor cases remain unexecuted, not green.
- [ ] INT-05: Verify exact combined SHA, clean worktree, unchanged source tips and no delivery; record evidence and limitations. Commit pending.

## Combined regression evidence (INT-04)

- Pure/in-process group: **295 passed**. Explicit files: `backend/tests/test_supervisor_cooperative_shutdown.py`, `test_supervisor_gap_detection.py`, `test_supervisor_port_probe_tristate.py`, `test_supervisor_pid_liveness.py`, `test_backtest_determinism.py`, `test_legacy_retirement_contracts.py`, `generator/test_registry_bootstrap_characterization.py`, `test_backtest_deletion_contract.py`, `test_retired_simulator_harness.py`, `test_supervisor_indeterminate_propagation.py` and ONLY `TestPostTriState`, `TestConfirmStopTimeoutHandling`, `TestSettleNotInitialized` from `test_supervisor_confirm_stop_tristate.py`.
- Cooperative wrapper + lifespan persistence in **separate pytest sessions**: **19 + 12 passed**; only test-owned Uvicorn children, ephemeral 127.0.0.1 ports and temporary SQLite. Sessions separated because the lifespan test mutates process env at import time.
- Legacy retirement refusal + import decoupling in separate sessions: **18 + 11 passed**; dummy credentials, no `.env` in integration, test-owned subprocesses only. `test_full_mode_fail_loud.py`: **8 passed** (mocked DB, no real `data` access).
- Root generator dispatch: **8 passed** from a disposable OS temp cwd outside every worktree with integration `PYTHONPATH` and inherited `PYTHONDONTWRITEBYTECODE=1`; a test-created log was removed with its disposable directory.
- Two hermetic supervisor script nodes (`TestRestartBackendTrackedPidRevalidation::test_stops_tracked_pid_cooperatively` and `TestGracefulShutdownPidRevalidation::test_stops_backend_pid_cooperatively`): **2 passed**; every PID/port/stop/spawn probe monkeypatched.
- Runner: `python -B -m pytest -p no:cacheprovider -q` on only the named scopes. Env: dummy Binance keys, empty Anthropic/OpenCode keys as applicable, no bytecode/user site. Preflight/postflight: `.env`, root `rtbflow.db`, `data/`, `logs/` absent in the combined worktree; no new tracked/untracked test residue. These observations do not prove live fidelity or whole-suite regression status.
- **NOT RUN / NOT CLAIMED:** 5 nodes in `test_supervisor_confirm_stop_tristate.py` (`TestRestartAbortSettleBeforeEnsure` ×4, `TestRestartConfirmStopBudget` ×1) contain unmocked real :8000/PID/process probes; running them would violate the isolation constraint. Full `pytest` backend scope, broad root suite, Nautilus suite and frontend suite not run: unsafe/unproven fixture isolation, not necessary for these narrowly scoped changes or dependencies absent locally. No live rehearsal, real backups, process stop, build, deploy or external network test.

## Open operational gate

The currently running old backend cannot acquire the new cooperative protocol. Its first stop may lose unsaved market events and interrupt capture; neither magnitude nor absence of loss is provable from disk snapshots. A later explicit maintenance-window authorization is required for ANY real stop, backup, deployment or recovery execution. A clean future Uvicorn receipt proves lifespan completion, not full HF/L2/liquidation recorder durability.
