# Verification Report: supervisor-data-safety-contract

## Verdict

**PASS WITH WARNINGS** — the previous blocking findings are closed and all requested targeted suites pass. One non-blocking warning remains from an additional API-live evidence run: system Python passes the API-live tests, while the Nautilus venv skips them because `fastapi` is not installed, and the system run emits an unawaited coroutine warning after completion.

## Mode

- Artifact mode: hybrid (`OpenSpec + Engram`)
- Strict TDD: active per apply-progress; strict TDD verification module loaded
- Services/builds: not run; no start/stop actions performed
- Real data/logs/results/caches/parquet payloads: not touched intentionally; tests used tmp/mocks
- Skills loaded: exact injected files `sdd-verify/SKILL.md` and `judgment-day/SKILL.md`, plus shared SDD return contract and strict TDD verify module

## Completeness

| Dimension | Result | Evidence |
|---|---:|---|
| Proposal/design/tasks/specs read | ✅ | `proposal.md`, `design.md`, `tasks.md`, both spec files, Engram apply-progress #2012, prior verify report |
| Tasks checked complete | ✅ | 20/20 tasks marked complete in `tasks.md`; apply-progress records corrective verify-blocker fixes |
| Previous blockers re-checked | ✅ | Source inspection + `backend/tests/test_supervisor_reliability.py` runtime coverage |
| Runtime evidence collected | ✅ | Requested targeted suites: 204 passed. Additional API-live evidence: 59 passed under system Python |
| Spec compliance | ✅ | All required scenarios have passing runtime coverage in the executed suites |
| Design coherence | ✅ | Implemented decisions match design guardrails; no blocking deviation found |

## Previous Blocker Closure

| Prior blocker | Status | Runtime evidence | Source evidence |
|---|---:|---|---|
| Untrusted non-responsive port-8000 occupant cannot trigger restart/start/cooldown in startup `data is None` path and logs ERROR | ✅ | `test_startup_no_response_untrusted_skips_restart_and_logs_error` passed in the 75-test backend command | `scripts/supervisor.py:1260-1269` logs `reason=untrusted_occupant` and does not call `_restart_backend()` when trust is untrusted |
| Untrusted non-responsive port-8000 occupant cannot trigger restart/start/cooldown in main-loop `data is None` path and logs ERROR | ✅ | `test_main_loop_no_response_untrusted_skips_restart_and_logs_error` passed | `scripts/supervisor.py:1424-1433` logs `reason=untrusted_occupant`, skips counters/cooldown/restart, and continues |
| No-response `dead` restart reason is persisted | ✅ | `test_no_response_dead_restart_persists_reason` passed | `scripts/supervisor.py:1459-1462` sets/saves `last_restart_reason = "dead"`; `_restart_backend(..., reason="dead")` also persists reason via `_record_restart_attempt()` |
| Tests assert ERROR records | ✅ | `test_error_logged_for_untrusted_occupant`, startup no-response, and main-loop no-response tests all inspect `caplog.records` at ERROR level | `backend/tests/test_supervisor_reliability.py:290-298`, `394-402`, `467-475` |

## Test Evidence

| Command | Result | Notes |
|---|---:|---|
| `python -m pytest backend/tests/test_supervisor_reliability.py backend/tests/test_data_downloader.py backend/tests/test_data_loader.py backend/tests/test_depth_hf_recorder.py backend/tests/test_depth_hf_recorder_race.py` | ✅ 75 passed | Supervisor safety, UTC windows, metadata-only parquet validation, DepthHF marker/sidecar/race |
| `python -m pytest scripts/test_supervisor_orphan_detection.py` | ✅ 52 passed | Boundary-safe orphan detection and untrusted occupant lifecycle regressions |
| `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_trading_supervisor.py` | ✅ 77 passed | Trading supervisor heartbeat/restart behavior with mocks |
| `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_api_live.py backend_nautilus/tests/test_api_live_sessions.py -rs` | ⚠️ 2 skipped | Skipped because `.venv-nautilus` lacks `fastapi`; not one of the requested commands |
| `python -m pytest backend_nautilus/tests/test_api_live.py backend_nautilus/tests/test_api_live_sessions.py -rs` | ✅ 59 passed | Additional proof for API stale/orphan snapshot behavior; emitted a post-run `RuntimeWarning` about `_watch_paper_process` never awaited |

Coverage analysis skipped — no cached coverage capability was provided for this SDD verify slice, and no build/type-check was run per instruction.

## Spec Compliance Matrix

| Requirement / Scenario | Status | Runtime Evidence | Source Evidence |
|---|---:|---|---|
| Project-owned port-8000 trust gate — trusted occupant | ✅ | `test_port_trusted_returns_trusted`; orphan detection suite | `scripts/supervisor.py::_get_backend_trust`, `_is_pid_trusted_backend` |
| Project-owned port-8000 trust gate — untrusted escalation logs ERROR + wait | ✅ | `test_error_logged_for_untrusted_occupant`; startup/main no-response ERROR tests | `_get_backend_trust()` logs ERROR with `untrusted_occupant` and PID |
| No control-plane interaction with untrusted backend | ✅ | `test_safe_kill_port_8000_blocks_untrusted`, `test_safe_recorder_flush_blocks_untrusted`, `test_confirm_stop_skips_when_untrusted`, startup/main no-response tests | Restart, stop/flush, recorder, startup, and no-response paths are trust-gated |
| Healthy:true readiness gate | ✅ | `TestHealthyTrueGate` passed | `_wait_for_backend()` requires `data.get("healthy", False)` |
| Restart debounce: transient busy within ceiling | ✅ | Backoff tests passed, including exact ceiling behavior | `_compute_no_response_backoff()` caps at 90s; below ceiling logs wait/no restart |
| Restart debounce: dead backend after ceiling persists reason | ✅ | `test_no_response_dead_restart_persists_reason` passed | `last_restart_reason = "dead"` persisted before restart and in restart bookkeeping |
| UTC day windows for klines/OI | ✅ | UTC boundary tests and downloader tests passed | `DataDownloader._utc_day_bounds()` uses timezone-aware UTC min/max; kline/OI callers use it |
| Parquet validation before skip-download | ✅ | Data downloader/loader tests passed while `pd.read_parquet` was monkeypatched to fail | `pyarrow.parquet.ParquetFile` footer/schema validation; wrong schema rejected |
| DepthHF single-writer protection | ✅ | DepthHF marker and race tests passed | `os.O_CREAT | os.O_EXCL`; live holder rejects; stale/corrupt marker reacquire handles `FileExistsError` |
| Orphan writer detected via sweep | ✅ | `test_orphan_sweep`; orphan detection suite | `_sweep_stale_depthhf_marker()` removes dead-PID markers only |
| Sidecar recovery visibility; no auto-merge | ✅ | Sidecar status/logging tests passed | `get_status()` exposes sidecars; `_log_recovery_sidecars()` warns; no auto-merge path found |
| Scenario-level tests reside in `backend/tests/test_supervisor_reliability.py` | ✅ | 53 reliability tests passed inside requested backend command | Required scenario families are represented in that file, with focused companion regression files for downloader/loader/race |
| Paper session stale snapshot after backend restart | ✅ | Additional `test_api_live.py` / `test_api_live_sessions.py` system-Python run: 59 passed | `live_routes.py` uses shared `_HEARTBEAT_STALE_S` and freshness helpers to mark stale running snapshots offline |
| Heartbeat threshold consistency | ✅ | `test_heartbeat_constant_shared_source`, `test_trading_supervisor_uses_shared_constant`, trading supervisor suite | `backend_nautilus/heartbeat_contract.py::HEARTBEAT_STALE_S = 45.0` imported by both consumers |

## TDD Compliance

| Check | Result | Details |
|---|---:|---|
| TDD Evidence reported | ✅ | Apply-progress #2012 contains TDD evidence tables, including verify-blocker fixes |
| All reported test files exist | ✅ | `test_supervisor_reliability.py`, `test_data_downloader.py`, `test_data_loader.py`, `test_depth_hf_recorder_race.py` exist |
| RED confirmed | ✅ | Apply-progress reports failing blocker tests before fixes; exact RED state cannot be re-run after implementation, but test files and assertions exist |
| GREEN confirmed | ✅ | Requested and additional relevant suites pass now |
| Triangulation adequate | ✅ | Corrective blockers cover helper, startup no-response, main-loop no-response, and dead-reason persistence |
| Safety net | ✅ | Existing supervisor/data/recorder/orphan/Nautilus suites executed successfully |

**TDD Compliance**: PASS

## Test Layer Distribution

| Layer | Tests | Files | Tools |
|---|---:|---:|---|
| Unit / isolated scenario | 204 requested + 59 additional | 8 | pytest, tmp paths, monkeypatch/mocks |
| Integration | 0 run as live services | 0 | Not used |
| E2E | 0 | 0 | Not used |

## Changed File Coverage

Coverage analysis skipped — no coverage tool capability was provided for this verify slice.

## Assertion Quality

| File | Status | Notes |
|---|---:|---|
| `backend/tests/test_supervisor_reliability.py` | ✅ | The previous ERROR assertion gap is closed; blocker tests assert behavior, state, calls skipped, and ERROR log contents |
| `backend/tests/test_data_downloader.py` | ✅ | Metadata-only tests explicitly fail if `pd.read_parquet` full scans are used |
| `backend/tests/test_data_loader.py` | ✅ | Wrong-schema availability tests assert missing/complete outputs, not only type/smoke checks |
| `backend/tests/test_depth_hf_recorder_race.py` | ✅ | Race test exercises production start path and asserts rejected start on `FileExistsError` |

No CRITICAL assertion-quality issue found in the changed/created test files relevant to this verify slice. Some sanity/type assertions remain paired with behavioral assertions and were not counted as blockers.

## Design Coherence

| Decision | Status | Notes |
|---|---:|---|
| Absolute `--app-dir <ROOT_DIR>` trust marker | ✅ | Implemented in `_start_uvicorn()` and used by trust detection |
| Untrusted listener: ERROR + wait, no restart/cooldown/recorder control | ✅ | Now enforced for healthy, degraded, startup no-response, and main-loop no-response paths |
| Reason-specific counters/reasons | ✅ | Counters persist; `last_restart_reason` persists `dead`/`degraded` paths |
| Recorder control plane gated by trust | ✅ | Recorder status/start/stop/flush paths are gated and tested |
| UTC downloader windows | ✅ | UTC helper wired into kline/OI callers |
| Parquet structural validation | ✅ | Footer/schema metadata validation avoids full payload reads |
| DepthHF marker + sidecar visibility | ✅ | Implemented and tested, including TOCTOU race guard |
| Shared heartbeat constant | ✅ | Shared constant imported by API and trading supervisor |

## Issues

### CRITICAL

None.

### WARNING

1. **Nautilus venv cannot execute API-live stale snapshot tests because `fastapi` is missing.** The same API-live suites pass under system Python, so contract behavior is proven in this environment, but dependency skew can hide API regressions if future verification only uses `.venv-nautilus`.
2. **Additional API-live test run emits a post-run `RuntimeWarning`:** `coroutine '_watch_paper_process' was never awaited`. The command exits green, but the warning should be cleaned up to keep warning-free verification.

### SUGGESTION

1. Add a small dependency/capability note to the SDD testing cache or project docs clarifying which Python environment owns `backend_nautilus/tests/test_api_live*.py`.
2. Consider running the API-live stale snapshot tests as part of the explicit target list for future paper-session-control verification, since the spec includes POST/start behavior beyond `trading_supervisor.py`.

## Final Verdict

**PASS WITH WARNINGS** — previous blockers are closed; requested targeted tests pass; full contract has runtime evidence. Do not block archive on the warnings, but clean up the API-live warning/dependency skew when convenient.
