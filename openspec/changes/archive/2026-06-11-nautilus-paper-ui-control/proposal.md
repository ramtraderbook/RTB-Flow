# Proposal: Paper Trading Start/Stop + Strategy Selection UI Control

## Intent

The Live/Paper panel (`NautilusLivePanel.jsx`) is monitor-only. To start or stop a Nautilus paper (Sandbox) session or pick a strategy, an operator must drop to the CLI (`run_live_nautilus.py --strategy ...`). Goal: drive the paper session lifecycle from the UI — select strategy + capital, Start/Stop — while preserving fidelity (native Sandbox fills, paper==replay parity) and the hard safety boundary (no path to testnet/real).

## Scope

### In Scope
- 3 endpoints in `backend_nautilus/api/live_routes.py`: `GET .../live/strategies`, `POST .../live/start` (`{strategy, capital?, leverage?}`), `POST .../live/stop`.
- Single active paper session: module-level state + watcher task; `409` if one already runs.
- Graceful stop via stop-file: `/stop` writes a stop-file; runner polls it and triggers its OWN shutdown (node.stop → `_save_state` → recorder.flush → dispose).
- Strategy-list endpoint (`backend/signals/strategies/*.yaml`, sorted mtime desc).
- Frontend `ControlBar` inside `NautilusLivePanel.jsx`: strategy `<select>` + capital input + Start/Stop, disabled by session state.
- Status via existing snapshot-file WS (`offline` on stop, running snapshot on start); optional capital pre-fill from `logs/live_paper_state.json`.

### Out of Scope
- NO testnet/real control in UI (CLI-only; start NEVER emits `--testnet-exec`).
- NO multi-session, NO new long-lived process manager (reuse Generator pattern).
- NO change to monitoring WS/snapshot mechanism beyond reading it.
- NO change to SandboxExecutionClient fill logic or paper==replay parity.

## Capabilities

### New Capabilities
- `paper-session-control`: UI-driven lifecycle (list/start/stop) of a single Nautilus paper session, single-session guard, stop-file graceful shutdown, and the testnet/real exclusion boundary.

### Modified Capabilities
- None. `paper-execution` and `paper-replay-parity` are preserved guardrails, not changed.

## Approach

Approach A (exploration recommendation): extend `live_routes.py` directly, copying the Generator's subprocess pattern (`_get_nautilus_venv_python` via `NAUTILUS_VENV_PATH`, `subprocess.Popen`, watcher, module-level session state) — copy, not import, keeping it self-contained. Start builds args explicitly (paper-only, no testnet flag). Stop writes a stop-file; runner gets a ~15-line poll loop setting `_shutdown_requested` so its existing graceful sequence runs (chosen over Windows hard-kill, which skips state save, and over CTRL_BREAK_EVENT). Main FastAPI never imports nautilus code — subprocess boundary holds.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/api/live_routes.py` | Modified | 3 endpoints + session state/watcher (~150 ln) |
| `frontend/src/components/nautilus/NautilusLivePanel.jsx` | Modified | `ControlBar` sub-component (~80 ln) |
| `scripts/run_live_nautilus.py` | Modified | Stop-file poll loop → graceful shutdown (~15 ln) |
| `backend/api/generator_routes.py` | Reference | Spawn/track/stop template (read-only) |
| `logs/live_paper_state.json` | Read | Optional capital pre-fill |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Orphan paper session on backend restart (`_current_process` lost) | Med | Expose pid in snapshot for recovery stop; detect liveness via heartbeat recency |
| Windows graceful-stop timing (5-15s) | High | Frontend "stopping..." state until WS `offline` |
| Stale stop-file kills next session | Med | Create/clean on `/start`, remove on graceful exit; ignore stale on startup |
| Strategy dropdown growth (generated YAMLs) | Low | Sort mtime desc |
| Accidental testnet/real exposure | Low | Start endpoint physically cannot construct `--testnet-exec`; PAPER-only args |

## Rollback Plan

Revert the three modified files. Endpoints are additive; the stop-file poll loop is inert when no stop-file exists, so the runner reverts to CLI/SIGTERM behavior. No data migration, no schema change.

## Dependencies

- `.venv-nautilus` present; `NAUTILUS_VENV_PATH` set (missing → `400`, no fallback).

## Success Criteria

- [ ] Operator picks strategy + capital, clicks Start → paper Sandbox session spawns; snapshot shows running.
- [ ] Stop → stop-file written; runner shuts down gracefully (`_save_state` + recorder flush); snapshot shows offline.
- [ ] Second Start while one runs → `409`.
- [ ] Missing venv → `400`.
- [ ] `--testnet-exec` never present in spawned args.

## Delivery Note

Single PR fits the ~400-line budget (backend ~150, frontend ~80, runner ~15 ≈ ~230). Recommended split for cleaner review: PR1 backend endpoints + runner stop-file, PR2 frontend ControlBar.
