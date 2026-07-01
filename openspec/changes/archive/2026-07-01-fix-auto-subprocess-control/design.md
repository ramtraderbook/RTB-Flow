# Design: Fix AUTO-run subprocess control-plane

Status: design (SDD) · Store: hybrid (this file + Engram `sdd/fix-auto-subprocess-control/design`)
Scope: control-plane / lifecycle ONLY. Nautilus dispatch/fill/execution path and SCREENING→VALIDATED promotion gates are UNCHANGED. MANUAL and LLM control-plane behavior must NOT regress.

## 1. Architecture approach

After legacy-engine retirement, EVERY Generator run (AUTO, MANUAL, LLM) is a Nautilus **subprocess**. The in-process task model (`engine._current_run`, `engine.request_pause/resume`) is dead code for these paths. The AUTO endpoints, however, still read the in-process model and lie.

**Single source of truth for AUTO liveness** = the triple already used correctly by the MANUAL path:

1. `_current_process.poll() is None` → OS subprocess still running (`generator_routes.py:973`, `754`).
2. `_current_run_id` → module-level id of the active run (`generator_routes.py:83`).
3. DB row (`storage.get_run_detail(run_id)`) → survives backend restart; the worker writes progress/terminal status directly (`worker.py:193`, `281`, `120`).

The design **mirrors the MANUAL watcher** (`_watch_nautilus_subprocess`, `generator_routes.py:872-906`), which already tracks `_current_process` in its `global` and nulls all three in `finally`. AUTO's watcher (`_watch_auto_nautilus`, `686-720`) is already structurally identical — the ONLY defect is that `start_run` never publishes `_current_process` to module scope (fix #3). Everything else is downstream of that plus missing failure cleanup and a mis-ordered worker guard.

No new state, no schema change, no new mechanism. We repair four leaks and convert two lies into honest signals.

## 2. Module map / data flow

```
POST /run (start_run)                    backend/api/generator_routes.py:576
  ├─ set _current_run_id = anticipated     :606
  ├─ save_manual_run_config (DB row)       :666
  ├─ _launch_nautilus_worker  ── spawns ─► backend/generator/worker.py (subprocess)
  │     n_proc, log                        :683       │  UPDATE status='in_progress' :193
  ├─ _current_process = n_proc  (LOCAL!)   :684       │  writes progress rows
  └─ _watch_auto_nautilus (asyncio task)   :686       │  UPDATE terminal status
        wait(n_proc) → final WS progress                worker.py:281
        finally: null the three globals     :716

POST /status  ── reads engine._current_run (DEAD) ──► lies "idle"      :1031  (FIX #1)
POST /stop    ── reads module _current_process ─────► None for AUTO    :973   (FIX #3)
POST /pause   ── engine.request_pause (DEAD no-op) ─► silent lie       :991   (FIX #6)
POST /resume  ── engine.request_resume (DEAD no-op)─► silent lie       :1011  (FIX #6)
Frontend loadStatus → GET /status → expects data.progress{run_id,status}  useGenerator.js:480
Frontend AUTO pause/resume buttons                     ConfigPanel.jsx:2174 (FIX #6 UI)
```

## 3. The six fixes (the HOW, grounded in file:line)

### FIX #3 — `stop_run` reaches the AUTO subprocess (GLM stash, confirmed complete)

Root cause: `start_run` declares `global _current_run_id, _current_task` at `generator_routes.py:582` but **not** `_current_process`. The assignment `_current_process = n_proc` at `:684` therefore binds a **local** name; module-level `_current_process` stays `None`. `stop_run` gates the SIGTERM on `_current_process is not None` (`:973`) → AUTO can never be OS-terminated.

Exact hunk (GLM `stash@{0}`, reviewed — correct and complete):

```python
# generator_routes.py:582
-    global _current_run_id, _current_task
+    global _current_run_id, _current_task, _current_process
```

That is the entire fix for #3. The nested `_watch_auto_nautilus` already declares the full `global` triple (`:687`), so its `finally` null-out (`:716-720`) becomes correct once the assignment reaches module scope. No other edit needed. Verified against the MANUAL path which does exactly this at `:749`.

### FIX #4 — Phantom run cleanup on launch failure

Root cause: `_current_run_id` is set at `:606`; `_launch_nautilus_worker` at `:683` is **not** wrapped. If it raises (venv/spawn error after state is set), the id stays populated and every future `/run` returns permanent `409` (`:584-588`). The DB `save_manual_run_config` block already has this pattern (`:676-679` clears `_current_run_id` on failure) — we extend it to the launch.

Structure (must re-raise 500, must not swallow):

```python
# generator_routes.py — replace bare launch at :683-684
try:
    n_proc, n_log_path = _launch_nautilus_worker(venv_python, run_id, db_path)
except Exception as exc:
    logger.exception("Fallo al lanzar Nautilus auto worker run=%s: %s", run_id, exc)
    _current_run_id = None
    _current_process = None
    raise HTTPException(status_code=500, detail=f"Error al lanzar worker: {exc}")
_current_process = n_proc
```

The `except` clears BOTH globals (requires FIX #3's `global` line to already list `_current_process`) then re-raises as HTTP 500 — the error surfaces, the run slot is freed. It does NOT catch the happy path assignment.

### FIX #1 — `/status` liveness (mirror MANUAL/DB, do not break MANUAL/LLM)

Root cause: `/status` reads `engine._current_run` (`:1039`), the deleted in-process progress, and returns `idle` for any live subprocess (AUTO **and** MANUAL are affected today; LLM has its own status route).

Redesign `/status` to read the liveness triple + DB, uniform for all subprocess run types:

```python
@router.get("/status")
async def get_status() -> dict:
    if _current_run_id is None:
        return {"status": "idle"}
    storage = _get_storage()
    try:
        run_detail = await storage.get_run_detail(_current_run_id)
    except Exception:
        run_detail = None
    proc_alive = _current_process is not None and _current_process.poll() is None
    if proc_alive:
        return {"status": "running", "run_id": _current_run_id, "progress": run_detail or {}}
    # process gone or untracked (backend restarted): trust DB non-terminal status
    if run_detail and run_detail.get("status") in ("pending", "in_progress", "paused"):
        return {"status": "running", "run_id": _current_run_id, "progress": run_detail}
    return {"status": "idle"}
```

Contract compatibility: the frontend `loadStatus` reads `data.progress` and derives `runType` from `progress.run_id` prefix, and `status` from `progress.status` (`useGenerator.js:484-497`). `get_run_detail` returns a dict carrying `run_id` and `status`, so the shape matches. This is a net improvement for MANUAL (previously also mis-reported idle) and does not touch the LLM status route — **no MANUAL/LLM regression**, only correctness restored via the shared DB source.

### FIX #2 — AUTO progress surfacing (align with the MANUAL DB-backed mechanism)

There is no incremental WS stream from a subprocess — the WS manager lives in the backend process, the worker only writes the DB. MANUAL surfaces progress by (a) the worker writing progress rows to the DB and (b) the frontend polling `/runs/{run_id}` / `/status` (documented at `run_manual` docstring `:744-745`); the watcher emits a **single final** WS `generator_progress` on process exit (`:884-897`). AUTO's watcher already does the identical final emit (`:698-711`). Therefore #2 requires **no new mechanism**: once FIX #1 makes `/status` return the live DB `progress` for AUTO, the existing frontend polling path surfaces AUTO progress exactly as it does for MANUAL. The design decision is explicit: **AUTO progress = DB-backed polling via `/status` + terminal WS emit, identical to MANUAL.** Real-time mid-run WS streaming from the subprocess stays out of scope.

### FIX #5 — worker guard ordering (GLM stash partial + 'error' normalization)

Root cause: `worker.py` marks the run `in_progress` at `:193-197` **before** the D5 legacy-engine guard (`:208-223`). A row persisted with `use_nautilus=false` is flipped to `in_progress`, then rejected — leaving an inconsistent transition and (see below) the wrong terminal status.

Reorder so **build storage + guard reject precede the in_progress UPDATE**:

```
current:  [5] UPDATE in_progress  →  [6] build GeneratorStorage  →  [6b] D5 guard reject
target:   [6] build GeneratorStorage  →  [6b] D5 guard reject (early return)  →  [5] UPDATE in_progress
```

GLM `stash@{0}` drafts moving the `GeneratorStorage` construction before the UPDATE — reviewed, correct, but **partial**: it does not move the guard itself, and it leaves the reject writing status `'failed'`. Two additions on top of the stash:

1. Move the D5 guard block (`:208-223`) to run immediately after storage build and **before** the UPDATE, with `return` on reject so a rejected run never reaches `in_progress`.
2. Write the reject as **`'error'`**, not `'failed'`. `storage.mark_run_failed` (`storage.py:1464`) writes `status='failed'`, but `stop_run`'s terminal check is `("completed","stopped","error")` (`generator_routes.py:959`) and the frontend renders on `status === 'error'` (`ProgressPanel.jsx:96,321`). A `'failed'` row is therefore NOT recognized as terminal — a real correctness bug, not merely cosmetic. Use the module helper `_mark_run_failed(conn, run_id, LEGACY_ENGINE_RETIRED_MSG)` (`worker.py:120`, writes `'error'`), which needs only `conn` (open since `:147`) and does not depend on storage:

```python
# worker.py — after building storage, before the in_progress UPDATE
if is_legacy_engine_requested(use_nautilus):
    logger.error("Run %s persisted with use_nautilus=false — legacy engine retired.", run_id)
    await _mark_run_failed(conn, run_id, LEGACY_ENGINE_RETIRED_MSG)  # writes status='error'
    return
# then: UPDATE ... status='in_progress' ...
```

Confirmation requested by the task: with the reorder, `storage` **is** available at guard time (GLM builds it first), so `storage.mark_run_failed` *would* work — but we deliberately use the conn-based `_mark_run_failed` to get `'error'` consistency without touching the shared `storage.mark_run_failed` method (which LLM paths also call — keep byte-for-byte).

### FIX #6 — pause/resume honest-reject for AUTO only (CRITICAL: shared endpoints)

`/pause` and `/resume` (`generator_routes.py:991-1028`) are SHARED by AUTO and MANUAL; LLM uses the separate `/llm/runs/{id}/pause|resume` route. Both shared handlers call `engine.request_pause/resume` — the deleted in-process path — so for AUTO they are silent no-op lies.

**Discriminator** (server-side, no DB read, matches the frontend's own convention at `useGenerator.js:212-214`): run_id prefix.
- AUTO: `gen_...` and NOT `gen_manual_...` (`start_run` uses `gen_{ts}` at `:605`)
- MANUAL: `gen_manual_{ts}` (`:776`)
- LLM: `llm_...` (separate route)

Helper:

```python
def _is_auto_run(run_id: str) -> bool:
    return run_id.startswith("gen_") and not run_id.startswith("gen_manual_")
```

Insert the AUTO branch AFTER the existing `_current_run_id` None/mismatch guards and BEFORE `engine.request_pause()` in both handlers:

```python
if _is_auto_run(_current_run_id):
    raise HTTPException(
        status_code=501,
        detail="Pause/resume no soportado para runs AUTO (subprocess Nautilus). Usá /stop.",
    )
engine = _get_engine()
engine.request_pause()   # unchanged — reached only by MANUAL
```

For MANUAL, `_is_auto_run` is `False` → falls through to the **exact** existing `engine.request_pause()` line → byte-for-byte MANUAL behavior preserved. LLM route untouched.

**501 vs 400 — decision: 501 Not Implemented.** The request is well-formed and the run is valid; what is missing is server capability (real subprocess pause/resume is explicitly deferred / out of scope). `501` is the honest semantic ("recognized, not implemented"); `400` would falsely blame the client for a malformed request. Choosing `501` also makes the deferred-feature status machine-readable for a future implementation.

**Frontend (FIX #6 UI).** The only AUTO pause/resume buttons live in `ConfigPanel.jsx:2174-2201` (`runType === 'auto'` block). MANUAL renders NO pause/resume button already; LLM's block (`:2202-2231`) is independent. Remove the `runType === 'auto'` pause/resume block so AUTO shows only STOP (`:2232`). The LLM block and STOP button stay byte-for-byte. `useGenerator.js` `pauseRun/resumeRun` non-LLM branches (`:380-389`, `:406-415`) become UI-unreachable but are left intact (harmless; the backend 501 is the real guard for direct callers). No color/style changes — complies with FRONTEND_STYLE_GUIDE.

## 4. GLM parked stash — handling

Explicit procedure: `git stash apply stash@{0}` on the change branch (`fix-auto-subprocess-control`), then review **hunk-by-hunk, not blind-apply** (per proposal + Engram `architecture/auto-subprocess-control-cluster` #2274). The stash ("WIP on master: 3b86954", 2 files, 10/10) covers:

| Fix | Stash coverage | Remaining design work |
|-----|----------------|-----------------------|
| #3  | **Complete** — adds `_current_process` to `start_run` global | none (accept hunk as-is) |
| #5  | **Partial** — moves `GeneratorStorage` build before the in_progress UPDATE | still must move the D5 guard itself before the UPDATE + switch reject to `_mark_run_failed` (`'error'`) |
| #1, #2, #4, #6 | not covered | full design above |

If `stash@{0}` is unavailable at apply time, both hunks are fully specified above and can be authored by hand — no dependency on the stash surviving.

## 5. Status normalization ('failed' vs 'error') — decision: INCLUDE (scoped)

Include the worker-guard normalization to `'error'` (FIX #5, via `_mark_run_failed`) because it is a real terminal-recognition bug, not cosmetic. Do NOT change the shared `storage.mark_run_failed` method (`storage.py:1464`) in this PR — it is called by LLM paths and altering it risks LLM regression; that global normalization is a **separate follow-up**. Scope here: worker AUTO/MANUAL guard reject writes `'error'`.

## 6. Test strategy

Backend (pytest, `backend/tests/`):
- **New `backend/tests/test_generator_run_control.py`** (imports `backend.api.generator_routes as _gr`, same pattern as `test_generator_nautilus_preflight.py:33`):
  - `test_status_running_when_auto_subprocess_alive` — set `_current_run_id` + fake `_current_process.poll()→None`, stub `get_run_detail`; assert `/status` = `running` with `progress.run_id`.
  - `test_status_idle_when_process_dead_and_db_terminal`.
  - `test_stop_terminates_auto_subprocess` — fake Popen; assert `terminate()` called (guards FIX #3 global leak; would fail on module `None`).
  - `test_phantom_run_cleared_on_launch_failure` — monkeypatch `_launch_nautilus_worker` to raise; assert 500 AND `_current_run_id is None` (FIX #4).
  - `test_pause_auto_returns_501` / `test_resume_auto_returns_501` — `_current_run_id='gen_1'`; assert 501.
  - `test_pause_manual_still_calls_engine` — `_current_run_id='gen_manual_1'`; assert `engine.request_pause` invoked (byte-for-byte MANUAL guard).
- **New `backend/tests/test_worker_guard_order.py`**:
  - `test_legacy_reject_before_in_progress` — row with `use_nautilus=false`; run `_run`; assert final status `'error'` and status was NEVER set to `in_progress` (spy the UPDATE order).

Frontend (Vitest, colocated):
- **New `frontend/src/components/generator/ConfigPanel.pauseHidden.test.jsx`** (pattern from `NautilusScreening.test.jsx`): render ConfigPanel with `runType:'auto', status:'generating'`; assert no `PAUSAR`/`REANUDAR` button; assert `DETENER` present. Second case `runType:'llm'` asserts pause/resume STILL render.

Regression gate: determinism + fidelity suites (`backend/tests/test_backtest_determinism.py`) must stay green — control-plane edits touch no indicator/replay/fill path, so they must not move.

## 7. Delivery — single PR (confirmed)

~300 changed lines (backend ~120 + frontend ~40 + tests ~150), under the 400-line budget; the six fixes are one cohesive control-plane concern with a shared root cause (#3's global leak). Single PR, no chaining. Rollback = revert the merge commit; no schema/data migration. Hot file `generator_routes.py`: keep every edit localized to the named line ranges, rebase early to avoid collision with the parallel indicator agent.

## 8. Risks / assumptions

- **Hot-file collision** (Med): `generator_routes.py` edits are line-localized (582, 683-684, 991-1028, 1031-1043); rebase before PR.
- **Prefix discriminator assumption** (Low): FIX #6 relies on `gen_` / `gen_manual_` / `llm_` id conventions (`:605,776`, `useGenerator.js`). If a future run type reuses `gen_` it must extend `_is_auto_run`. Documented in the helper.
- **`get_run_detail` shape** (Low): `/status` assumes the dict carries `run_id`+`status`; verified against frontend `loadStatus` expectations.
- **Deferred**: real subprocess pause/resume signaling; global `storage.mark_run_failed` 'failed'→'error' normalization (follow-up).
- **Inviolable, unaffected**: Nautilus dispatch/fill/execution and SCREENING→VALIDATED gates are not in any touched path.
