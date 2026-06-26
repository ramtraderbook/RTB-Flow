# Delta for paper-session-control

> Change: repair-nautilus-paper-runtime-fidelity-round2
>
> Source: Round 2 fidelity repair — SIGINT graceful stop for standalone runner.

## ADDED Requirements

### Requirement: Direct SIGINT/SIGTERM schedules graceful node.stop()

The standalone runner (`run_live_nautilus.py`) MUST schedule `node.stop()` on the event loop thread when a direct SIGINT or SIGTERM signal is received. The signal handler MUST set a `_shutdown_requested` boolean guard before scheduling the stop to prevent double-stop races. The graceful shutdown sequence (state save, recorder flush, dispose) MUST proceed identically to the stop-file path.

#### Scenario: Ctrl+C during running session

- GIVEN a standalone paper session is running via `run_live_nautilus.py`
- WHEN the operator sends SIGINT (Ctrl+C)
- THEN `_shutdown_requested` is set to `True`
- AND `node.stop()` is scheduled on the event loop via `call_soon_threadsafe`
- AND the graceful shutdown sequence executes (state save → recorder flush → dispose)

#### Scenario: Double SIGINT guard prevents double-stop

- GIVEN `_shutdown_requested` is already `True` from a prior signal
- WHEN a second SIGINT is received
- THEN no additional `node.stop()` call is scheduled
- AND the in-progress shutdown continues undisturbed

#### Scenario: Stop-file watcher and SIGINT coexist

- GIVEN a stop-file triggers shutdown via the stop-file watcher thread
- WHEN SIGINT arrives concurrently
- THEN the `_shutdown_requested` guard prevents a duplicate `node.stop()` schedule
- AND shutdown proceeds exactly once
