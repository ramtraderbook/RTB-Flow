# Design: Paper Trading Start/Stop + Strategy Selection UI Control

## Technical Approach

Approach A (FIXED): extend `backend_nautilus/api/live_routes.py` with 3 endpoints + module-level
single-session state, copying (not importing) the Generator subprocess pattern. The main FastAPI
process never imports `nautilus_trader` — it only spawns the `.venv-nautilus` subprocess
(`scripts/run_live_nautilus.py`) and reads the existing snapshot file. Stop is **graceful via a
stop-file**: `/stop` writes a sentinel; a new daemon watcher thread inside the runner detects it and
calls `node.stop()`, which unblocks `node.run()` and runs the existing finally sequence
(`node.stop → _save_state → recorder.flush → dispose`). Status/visibility flows through the
**existing snapshot-file WS** — no new WS, no new hook.

## Component Diagram

```
Browser ── NautilusLivePanel.jsx
   │  ControlBar: <select strategy> + capital input + Start/Stop
   │      GET  /api/nautilus/live/strategies   (fetch once)
   │      POST /api/nautilus/live/start
   │      POST /api/nautilus/live/stop
   │  StatusBar/panel  ←── WS /ws/nautilus/live (existing useNautilusLive)
   ▼
FastAPI (std venv) ── live_routes.py
   │  module state: _paper_process,_paper_pid,_paper_strategy,_paper_started_ts
   │  Popen(venv-nautilus python, run_live_nautilus.py --strategy ... [--capital --leverage])
   │  asyncio watcher: await to_thread(proc.wait) → clear state + rm stop-file
   │  /stop → write logs/live_paper_stop.request
   ▼
run_live_nautilus.py (.venv-nautilus subprocess)
   │  on boot: delete stale stop-file BEFORE starting watcher
   │  _StopFileWatcherThread (daemon, poll 1s) → node.stop() + set _shutdown_requested
   │  _PublisherThread → logs/live_state_snapshot.json (+ NEW: pid field)
   │  finally: node.stop → _save_state → recorder.flush → dispose → rm stop-file
   ▼
logs/live_state_snapshot.json ──(mtime poll 500ms)──► WS clients
```

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|---|---|---|---|
| Stop mechanism | Stop-file → runner watcher calls `node.stop()` | `proc.terminate()` (Windows `TerminateProcess`) / `CTRL_BREAK_EVENT` | Hard-kill skips `_save_state`/recorder flush → loses paper capital & parity capture. Stop-file = clean graceful path on Windows. |
| Where stop is observed | NEW `_StopFileWatcherThread` daemon calling `node.stop()` | "set `_shutdown_requested` in a main loop" | `node.run()` BLOCKS the main thread (line 1143); there is no pollable main loop. Only a side thread calling `node.stop()` can unblock it. Setting `_shutdown_requested` alone does not return `node.run()`. |
| Endpoint location | Extend `live_routes.py` | New `paper_routes.py` + main.py edit | Minimal surface; status channel already lives here; no main.py touch. |
| Orphan detection | snapshot `pid` + `heartbeat_ts` recency | track only in-process Popen | After a backend restart `_paper_process` is None but the subprocess may still run. |
| Stale-file safety | runner deletes pre-existing file on boot + `/start` deletes first | trust existence only | Prevents a leftover file from instantly killing the next session. |

## Stop-File Lifecycle

Path: `logs/live_paper_stop.request` (sibling of the snapshot).

```
CREATE   POST /stop  → write file (empty/timestamp), set local _paper_stopping
BOOT     runner startup → if file exists, DELETE it BEFORE starting watcher
                          (so only a file created after boot counts)
POLL     _StopFileWatcherThread (daemon, every 1s) → if file exists:
             _shutdown_requested.set(); node.stop()
UNBLOCK  node.run() returns → finally: node.stop()(idempotent)→_save_state→
             recorder.flush()→node.dispose()→ DELETE stop-file
CLEANUP  live_routes watcher (await to_thread(proc.wait)) → clear module state
             + DELETE stop-file (idempotent belt-and-suspenders)
START    POST /start → DELETE any stale stop-file BEFORE Popen
```

Sequence (happy stop): UI Stop → POST /stop writes file → runner watcher sees it (≤1s) →
`node.stop()` → finally runs graceful seq → publisher writes `{"status":"offline"}` → WS pushes
`offline` → UI re-enables Start. Frontend shows local "Deteniendo…" until WS reports offline
(graceful stop ~5–15s on Windows).

## New / Changed Signatures

`live_routes.py` (new):
```python
# module state
_paper_process: subprocess.Popen | None = None
_paper_pid: int | None = None
_paper_strategy: str | None = None
_paper_started_ts: float | None = None
_STOP_FILE = _PROJECT_ROOT / "logs" / "live_paper_stop.request"
_SESSION_LOG = _PROJECT_ROOT / "logs" / "live_paper_session.log"
_HEARTBEAT_STALE_S = 6.0

def _get_paper_venv_python() -> str          # mirror generator _get_nautilus_venv_python; 400 if missing
def _session_is_live() -> bool               # owned Popen alive OR snapshot status==running & heartbeat fresh
async def _watch_paper_process(proc) -> None # await to_thread(proc.wait); clear state; rm stop-file

class StartPaperBody(BaseModel):
    strategy: str
    capital: float | None = None
    leverage: int | None = None

@router.get("/api/nautilus/live/strategies")   # -> {"strategies": [basename,...]}  sorted mtime desc
@router.post("/api/nautilus/live/start")        # body StartPaperBody -> {"status":"started","pid","strategy"} | 400 | 409
@router.post("/api/nautilus/live/stop")         # -> {"status":"stop_requested"} or {"status":"not_running"} (200 idempotent)
```

`/start` arg construction (SAFETY BOUNDARY — only place args are built):
```python
cmd = [venv_python, "scripts/run_live_nautilus.py", "--strategy", body.strategy]
if body.capital  is not None: cmd += ["--capital",  str(body.capital)]
if body.leverage is not None: cmd += ["--leverage", str(body.leverage)]
# NEVER appends --testnet or --testnet-exec. No branch can add them.
```

`run_live_nautilus.py` (~15 lines): new `_StopFileWatcherThread` (mirrors `_HeartbeatThread`),
delete stale stop-file on boot, `.start()` before `node.run()`, `.stop()` in finally + `os.remove`
stop-file in finally. Add `"pid": os.getpid()` to `_build_snapshot()` return dict AND to the
`stop()` offline payload (needed for orphan detection). `--testnet-exec` path untouched.

`NautilusLivePanel.jsx` (~80 lines): `ControlBar` sub-component. `useState` for strategy list,
selected strategy, capital, and local `stopping` flag; `useEffect` fetches `/strategies` on mount.
Disabled logic: `state.status==='offline'` → Start enabled / Stop disabled; running → Stop enabled /
Start disabled; after Stop press → `stopping=true` (Stop disabled, label "Deteniendo…") until WS
reports offline. Capital input pre-fills from `state.capital` when available. European number format
(`formatNumber`), Spanish labels matching the panel. Rendered at top of panel above `StatusBar`.

## Data Flow

Control: ControlBar → POST → live_routes spawns/stops subprocess.
Status: subprocess → snapshot file → existing WS → `useNautilusLive` → panel (unchanged path).

## File Changes

| File | Action | ~Lines | Description |
|---|---|---|---|
| `backend_nautilus/api/live_routes.py` | Modify | ~150 | 3 endpoints + module session state + venv resolver + liveness/orphan check + async watcher |
| `scripts/run_live_nautilus.py` | Modify | ~15 | `_StopFileWatcherThread`, boot stale-delete, finally cleanup, `pid` in snapshot+offline |
| `frontend/src/components/nautilus/NautilusLivePanel.jsx` | Modify | ~80 | `ControlBar` (select + capital + Start/Stop, disabled-by-state, fetch /strategies) |
| `backend/api/generator_routes.py` | Reference | 0 | Read-only spawn/watch/stop template |
| `logs/live_paper_state.json` | Read | 0 | Optional capital hint (via snapshot `capital`) |

## Orphan-On-Restart Handling

After a backend restart `_paper_process is None`. `_session_is_live()` then reads the snapshot:
if `status=='running'` and `now - heartbeat_ts/1000 < _HEARTBEAT_STALE_S`, a session is live
(orphaned). `/start` returns 409 in that case. `/stop` still works — it writes the stop-file, which
the orphan runner's watcher consumes (no pid needed to stop). Snapshot `pid` is exposed for
diagnostics/optional `os.kill` recovery if the stop-file path ever fails.

## Error / Stop Flows

- Missing/invalid `NAUTILUS_VENV_PATH` → `/start` 400.
- Second `/start` while live (owned or orphan) → 409.
- `Popen` failure → 500, state stays clear.
- `/stop` with no live session → 200 `{"status":"not_running"}` (idempotent).
- Subprocess exits on its own → async watcher clears state + removes stop-file → WS goes offline.

## Testing Strategy

| Layer | What | How |
|---|---|---|
| Unit | arg builder never contains `--testnet*`; stale-file delete order | pytest on helper functions |
| Integration | start→snapshot running; stop-file→graceful offline; 409 on double start; 400 on missing venv | spawn real subprocess against a short-lived strategy |
| Manual/E2E | ControlBar select/Start/Stop, "Deteniendo…" until offline | UI smoke |

## Migration / Rollout

No migration. Endpoints additive; stop-file poll inert when no file exists (runner falls back to
CLI/SIGTERM). Rollback = revert the 3 files.

## Delivery Recommendation

Split into **two stacked PRs** (cleaner review, isolates the safety-critical backend):
- PR1 — backend: `live_routes.py` endpoints + `run_live_nautilus.py` stop-file/pid (~165 lines).
- PR2 — frontend: `ControlBar` in `NautilusLivePanel.jsx` (~80 lines).

Total ~245 lines, under the 400-line budget; a single PR is acceptable but the split keeps the
testnet/real safety boundary in its own reviewable unit.

## Open Questions

- [ ] Confirm `node.stop()` is safe to call from a daemon thread in this Nautilus version
      (expected yes; finally already calls it). If not, fall back to `os.kill(os.getpid(), SIGINT)`
      from the watcher to trigger Nautilus's own handler.
