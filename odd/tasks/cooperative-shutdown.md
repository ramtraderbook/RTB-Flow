# Cooperative backend shutdown — isolated work

Workspace: `C:/Users/Administrator/Desktop/RTB-Flow-cooperative-shutdown`; branch: `feat/cooperative-shutdown`; base: `822f91e94aad84b57356ddda169e6b714a3fea42`.

## Scope and safety

Provide a minimal, independently tested cooperative shutdown route for the existing Windows supervisor. The first shutdown of the **already-running old backend** is a mandatory acceptance condition. Never touch active services, live data/configuration, Hermes, master, or retirement candidate `099b695ab56742f3313a4f33673266af2e4d6e01`. RDD stays clone-local disabled. No production installation, merge, push, restart, or build. Synthetic test resources stay inside this worktree.

## Tasks

- [x] CS-01: Establish old-process shutdown capabilities and test isolation; distinguish verified mechanisms from assumptions. Route: delegated read-only scout, official Microsoft/Python docs, isolated synthetic process test. Evidence commit: `317e2af8ab34700ad9f725d3a84cb332a3fdbf0d`.
- [ ] CS-02: Implement the smallest cooperative control path only after a safe first-stop route for the existing old process is authorized and proven; strict TDD RED/GREEN. Route: one scoped writer for multiple non-trivial files. **Blocked:** old process has no console channel, shutdown IPC or full-drain endpoint.
- [ ] CS-03: Exercise a real isolated process with synthetic pending data, plus error/timeout fail-closed cases and applicable suites. Route: independent verifier. Commit: pending.
- [ ] CS-04: Independent review and operator integration/recovery procedure, including first-stop proof and explicit limitations. Commit: pending.

## Evidence and open gate

- Baseline `scripts/supervisor.py::_start_uvicorn` uses `CREATE_NO_WINDOW` without `CREATE_NEW_PROCESS_GROUP`; `cmd_stop` calls `_kill_pid`, which uses `taskkill /F`. `backend/main.py` lifespan independently flushes DepthRecorder, HF/L2, LiquidationRecorder, pending aggressive orders, and SQLite before closure. Prior isolated supervisor tests: 255 passed; they do not prove the lifespan runs under forced termination.
- Official Microsoft documentation says `CREATE_NO_WINDOW` leaves the console handle unset, while `GenerateConsoleCtrlEvent` reaches only a console process group sharing the sender's console; process groups require creation with `CREATE_NEW_PROCESS_GROUP`. Python documentation says Windows `terminate()` uses `TerminateProcess`, not a catchable SIGTERM.
- The current backend code exposes stop routes for Depth, HF and L2 recorders but not for its Uvicorn server, LiquidationRecorder, or aggressive-order final flush. A new route in changed source would not appear inside an already-running old Python process. **Gate: no verified first-stop mechanism yet; do not claim the future fix alone satisfies acceptance.**
- Synthetic probe (worktree-local `tmp/test-isolation/test_old_process_stop.py`, not a production source change): `python -B -m pytest -p no:cacheprovider -q tmp/test-isolation/test_old_process_stop.py` → **1 passed, exit 0**. One real child launched with the old `CREATE_NO_WINDOW` flag did not handle a targeted `CTRL_BREAK_EVENT`; exact-PID `taskkill /F` did not execute its `atexit` synthetic pending-data flush. This is a negative process-control result, not an end-to-end uvicorn proof or authorization for live forced stop.
- The old process's missing group/console and absent shutdown/drain IPC are creation-time/in-memory properties. A prospective fix cannot retroactively install those into the already-running backend. HF/L2 endpoints prove only their own flush contracts, not liquidation, pending aggressive orders, or uvicorn lifespan. **Stop for a genuine acceptance/scope decision before implementing an unprovable first-stop claim.**

## Sources

- [Microsoft process creation flags](https://learn.microsoft.com/en-us/windows/win32/procthread/process-creation-flags): `CREATE_NO_WINDOW` leaves the console handle unset; new process-group flag is creation-time.
- [Microsoft GenerateConsoleCtrlEvent](https://learn.microsoft.com/en-us/windows/console/generateconsolectrlevent): target must be a console process group sharing the caller's console.
- [Python subprocess on Windows](https://docs.python.org/3/library/subprocess.html): `terminate()` calls `TerminateProcess`; CTRL events require appropriate process-group creation.
