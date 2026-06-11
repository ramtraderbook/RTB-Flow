# Tasks: Nautilus Paper UI Control

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~245 (PR1 ~165, PR2 ~80) |
| 400-line budget risk | Low |
| Chained PRs recommended | Yes |
| Suggested split | PR1 (backend + runner + tests) → PR2 (frontend ControlBar) |
| Delivery strategy | ask-on-risk |
| Chain strategy | stacked-to-main |

Decision needed before apply: Yes
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Backend endpoints + runner stop-file/pid + tests | PR1 | Isolates testnet/real safety boundary in one reviewable unit; base = feat/nautilus-testnet-execution |
| 2 | Frontend ControlBar | PR2 | Depends on PR1 endpoints; base = PR1 branch |

---

## Phase 1: Foundation — Module State and Helpers (PR1)

- [x] 1.1 `backend_nautilus/api/live_routes.py`: Add module-level state (`_paper_process`, `_paper_pid`, `_paper_strategy`, `_paper_started_ts`, `_STOP_FILE=logs/live_paper_stop.request`, `_SESSION_LOG`, `_HEARTBEAT_STALE_S=6.0`).
- [x] 1.2 `live_routes.py`: Add `StartPaperBody(BaseModel)` — `strategy:str`, `capital:float|None`, `leverage:int|None`.
- [x] 1.3 `live_routes.py`: Implement `_get_paper_venv_python() -> str` — mirrors generator resolver; HTTP 400 if `NAUTILUS_VENV_PATH` absent/nonexistent. Satisfies: *Venv not configured*.
- [x] 1.4 `live_routes.py`: Implement `_session_is_live() -> bool` — Popen alive OR snapshot `status==running` && `now − heartbeat_ts/1000 < HEARTBEAT_STALE_S`. Satisfies: *Stale snapshot after restart* (orphan gate).

## Phase 2: Core Endpoints (PR1)

- [x] 2.1 `live_routes.py`: `GET /api/nautilus/live/strategies` — glob `backend/signals/strategies/*.yaml`, return base-names sorted by mtime desc; no subprocess. Satisfies: *Strategies present*, *No strategies found*.
- [x] 2.2 `live_routes.py`: `POST /api/nautilus/live/start` — delete stale stop-file → venv check (400) → `_session_is_live()` guard (409) → build args (`[venv_python, scripts/run_live_nautilus.py, --strategy, ...]`, append `--capital`/`--leverage` if present, **NEVER `--testnet` or `--testnet-exec`**) → `Popen` → `asyncio.create_task(_watch_paper_process)` → return `{status, pid, strategy}`. Satisfies: *Successful start*, *Testnet exclusion*, *Duplicate start*, *Stale stop-file cleaned on start*.
- [x] 2.3 `live_routes.py`: `POST /api/nautilus/live/stop` — write `_STOP_FILE`; return `{status:"stop_requested"}`; if no session, return 200 `{status:"not_running"}`. Satisfies: *Stop requested while running*, *Stop while not running*.
- [x] 2.4 `live_routes.py`: `_watch_paper_process(proc)` async — `await asyncio.to_thread(proc.wait)`; clear all module state; remove stop-file (idempotent).

## Phase 3: Runner Changes (PR1)

- [x] 3.1 `scripts/run_live_nautilus.py`: Add `_StopFileWatcherThread` daemon — polls `_STOP_FILE` every 1 s; on detection sets `_shutdown_requested`, calls `node.stop()`. Satisfies: *Stop requested while running* (runner side).
- [x] 3.2 `run_live_nautilus.py`: Boot-time: delete pre-existing stop-file before `watcher_thread.start()`; call `.start()` before `node.run()`. Satisfies: *Stop-file lifecycle* boot invariant.
- [x] 3.3 `run_live_nautilus.py`: Add `"pid": os.getpid()` to `_build_snapshot()` return dict AND to `stop()` offline payload. Satisfies: *Stale snapshot after restart* (orphan diagnostics).
- [x] 3.4 `run_live_nautilus.py`: In `finally` block: call `watcher_thread.stop()`, then `os.remove(_STOP_FILE)` if exists. Satisfies: *Stop-file removed after graceful exit*.

## Phase 4: Tests (PR1)

- [x] 4.1 `tests/test_paper_session_control.py`: `GET /strategies` returns sorted base-names. Scenario: *Strategies present*.
- [x] 4.2 Same file: `GET /strategies` returns `[]` when directory empty. Scenario: *No strategies found*.
- [x] 4.3 Same file: `POST /start` spawns with correct venv python; assert `--testnet-exec` absent from args. Scenarios: *Successful start* + *Testnet exclusion (hard boundary)*.
- [x] 4.4 Same file: Second `POST /start` returns 409. Scenario: *Duplicate start*.
- [x] 4.5 Same file: `POST /start` returns 400 when `NAUTILUS_VENV_PATH` unset. Scenario: *Venv not configured*.
- [x] 4.6 Same file: `POST /stop` writes stop-file. Scenario: *Stop requested while running*.
- [x] 4.7 Same file: `POST /start` removes stale stop-file before `Popen`. Scenario: *Stale stop-file cleaned on start*.

## Phase 5: Frontend ControlBar (PR2)

- [x] 5.1 `frontend/src/components/nautilus/NautilusLivePanel.jsx`: Add ControlBar — `useState` for `strategyList`, `selectedStrategy`, `capital`, `stopping`; `useEffect` fetches `/api/nautilus/live/strategies` on mount.
- [x] 5.2 Same file: Wire Start button → `POST /start`; disabled when `status !== "offline"` or no strategy selected. Scenarios: *Idle state*, *Running state*.
- [x] 5.3 Same file: Wire Stop button → `POST /stop`; on click set `stopping=true`, show "Deteniendo…"; re-enable idle UI when WS snapshot reports `offline`. Scenario: *Stop in progress*.
- [x] 5.4 Same file: Disabled-by-status matrix — Start enabled only `offline`; Stop enabled only `running`; both disabled while `stopping`. Scenarios: *Idle state*, *Running state*, *Stop in progress*.
- [x] 5.5 `frontend/src/components/nautilus/ControlBar.test.jsx`: 6 tests covering all scenarios. All pass (24/24 total). Scenario: *Idle state*, *Running state*, *Stop in progress*, error surfacing.
