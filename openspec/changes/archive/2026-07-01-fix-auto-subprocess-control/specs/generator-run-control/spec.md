# Generator Run Control Specification (New Capability)

## Purpose

An AUTO Generator run is always a Nautilus subprocess (no in-process engine task). This capability defines the control-plane contract for AUTO runs: liveness-based `/status`, progress surfacing on the WS, `/stop` reaching the subprocess, phantom-run cleanup on launch failure, worker-side guard ordering, and an honest-reject contract for pause/resume — scoped strictly to AUTO. MANUAL and LLM run control paths are explicitly unaffected.

## Requirements

### Requirement: Status Reflects AUTO Subprocess Liveness

`GET /status` MUST determine AUTO run liveness from `_current_process.poll()` combined with `_current_run_id` and the DB run row — NOT from the in-process `engine._current_run` object, which is never populated for AUTO subprocess runs.

#### Scenario: Active AUTO subprocess reports running

- GIVEN an AUTO run was started and `_current_process` is alive (`poll()` returns `None`) and `_current_run_id` is set
- WHEN `GET /status` is called
- THEN the response status is `running`, not `idle`, and includes progress derived from the DB run row

#### Scenario: Exited subprocess with no cleanup does not falsely report running

- GIVEN `_current_process.poll()` returns a non-`None` exit code
- WHEN `GET /status` is called
- THEN the response reflects the terminal DB status (not a stale `running`)

### Requirement: AUTO Progress Reaches the WebSocket

Progress for an AUTO run MUST be surfaced to the frontend via WS `generator_progress` messages sourced from the subprocess worker's DB-backed progress writes, mirroring the existing MANUAL watcher path.

#### Scenario: Progress updates during an active AUTO run

- GIVEN an AUTO subprocess run is executing and writing progress to the DB
- WHEN the backend's watcher polls run state
- THEN a `generator_progress` WS message is emitted reflecting current DB progress (not frozen/stale)

### Requirement: Stop Reaches the AUTO Subprocess

`start_run` MUST declare `_current_process` in its `global` statement so the module-level reference is not shadowed locally. `POST /stop` MUST be able to terminate an active AUTO subprocess via `_current_process`.

#### Scenario: Stop terminates an active AUTO run

- GIVEN an AUTO run is active with a live subprocess assigned to the module-level `_current_process`
- WHEN `POST /stop` is called with the matching `run_id`
- THEN the DB `stop_requested` flag is set AND the OS process receives SIGTERM if still alive

### Requirement: Failed Launch Clears Run State

If `_launch_nautilus_worker` raises after `_current_run_id` has been set, the run-state globals (`_current_run_id`, `_current_process`) MUST be cleared so a subsequent `POST /run` is not permanently blocked by a stale 409.

#### Scenario: Launch failure does not leave a phantom run

- GIVEN `_current_run_id` was set to an anticipated run id
- WHEN `_launch_nautilus_worker` raises an exception
- THEN `_current_run_id` and `_current_process` are reset to `None` AND the caller receives an error response (not a silent 200)

#### Scenario: Next run request succeeds after a cleared failure

- GIVEN a prior launch failure was cleaned up per the scenario above
- WHEN `POST /run` is called again
- THEN it is accepted (no 409 "Ya hay un run en curso" for the phantom run)

### Requirement: Worker Rejects Legacy Config Before Marking In-Progress

`worker.py` MUST validate persisted run config (reject `use_nautilus=false`) BEFORE issuing the `in_progress` status UPDATE, so a rejected run never transitions through `in_progress`.

#### Scenario: Legacy-engine config rejected pre-UPDATE

- GIVEN a persisted run config has `use_nautilus=false`
- WHEN the worker subprocess starts processing that run
- THEN the reject/guard check runs and fails the run BEFORE the DB status is set to `in_progress`

### Requirement: Pause/Resume Honest-Reject for AUTO Only

`POST /pause` and `POST /resume` MUST return an explicit unsupported-for-AUTO error (HTTP 501, or HTTP 400 with a clear message) when the currently active run is an AUTO subprocess run. This capability MUST NOT change pause/resume behavior for MANUAL or LLM runs, which use a different, already-functioning control path.

#### Scenario: Pause rejected for an active AUTO run

- GIVEN the active run (`_current_run_id`) is an AUTO subprocess run
- WHEN `POST /pause` is called with the matching `run_id`
- THEN the response is an explicit unsupported error (501 or 400) stating pause is not supported for AUTO runs; `engine.request_pause()` (the deleted in-process path) is NOT invoked

#### Scenario: Resume rejected for an active AUTO run

- GIVEN the active run is an AUTO subprocess run and a resume is requested
- WHEN `POST /resume` is called with the matching `run_id`
- THEN the response is an explicit unsupported error (501 or 400); `engine.request_resume()` is NOT invoked

#### Scenario: MANUAL run pause/resume is unchanged

- GIVEN the active run is a MANUAL run (not AUTO)
- WHEN `POST /pause` or `POST /resume` is called with the matching `run_id`
- THEN behavior is identical to pre-change (existing MANUAL control path), unaffected by the AUTO honest-reject logic

#### Scenario: LLM run pause/resume is unchanged

- GIVEN an LLM run is active and paused/resumed via `POST /llm/runs/{id}/pause` (or `/resume`)
- WHEN that endpoint is called
- THEN behavior is identical to pre-change; this capability does not touch the LLM-specific endpoint
