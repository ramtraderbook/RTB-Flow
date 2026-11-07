# Design: Multi-Bot Fleet Dashboard MVP (Paso 11)

**Status**: Phase 1 MVP implemented at `/fleet`. This document records the shipped architecture, not a pending implementation plan. Phase 2+ remains deferred.

**Operational limit**: a working fleet lane does not establish a validated strategy or authorize promotion. Strategy validation remains a separate Paso 7 milestone.

## What already exists (verified in code)

| Piece | State |
|---|---|
| `scripts/trading_supervisor.py` | Full multi-node lane: `NodeSpec` (via `--node` flags or YAML/JSON `--config {nodes:[...]}`), `NodeSupervisor` state machine (STARTING/RUNNING/RESTARTING/STOPPING/STOPPED/HALTED), heartbeat-stale kill, backoff 5→300s, crash ceiling → `gaveup.json`, fidelity guard blocking `compat_fixed_slippage`. Foreground CLI; `--hold` keeps it ticking when all nodes are terminal (default OFF). Publishes fleet state and consumes file requests; the API does not own its processes. NOT a daemon. |
| File command bus | `logs/sessions/<id>/stop.request` (honored by supervisor: STOPPED, no restart) and `flatten.request` (honored by the runner). Both already written by the API. |
| `backend_nautilus/api/live_routes.py` | `GET /sessions` (scans `logs/sessions/*/snapshot.json` + `gaveup.json` + legacy singleton), `GET /sessions/{id}/state`, `POST /stop?session_id=` and `POST /flatten?session_id=` **already work per-session for supervised nodes**. Auth: `require_live_api_token` (opt-in `RTB_LIVE_API_TOKEN`, loopback default) + `require_mainnet_token` (fail-closed for mainnet snapshots). HTTP can never arm real execution. |
| `backend_nautilus/api/fleet_routes.py` | Fleet state and declared-node Start/Stop/Restart endpoints over the file-command bus. |
| Frontend | `FleetPage.tsx` + `useFleetState.ts` provide `/fleet`: declared nodes, supervisor/node status, heartbeat/backoff visibility and Start/Stop/Restart controls. `NautilusLivePage.tsx` + `SessionSelector.tsx` remain the per-session monitoring/detail lane. |

**Implemented coverage**: fleet state publication, terminal-node start, restart control and opt-in `--hold` are shipped. Existing regression suites include `backend_nautilus/tests/test_trading_supervisor.py`, `backend_nautilus/tests/test_fleet_routes.py`, `frontend/src/pages/FleetPage.test.jsx` and `frontend/src/hooks/useFleetState.test.ts`. Their presence is not evidence of a current live operational session.

## Architecture Decisions

### D1 — Control architecture: supervisor stays sole process owner; API is a stateless file-bus client

| Option | Tradeoff | Decision |
|---|---|---|
| (a) Supervisor daemon + IPC (socket/pipe) | New protocol, Windows named-pipe pain, daemon lifecycle mgmt — rabbit hole | Rejected |
| (b) API spawns/kills nodes directly reusing supervisor as library | Dual ownership: API-spawned node has no crash supervision; two writers of the same session dir; race city | Rejected |
| (c) Extend the existing file-command bus: API reads state files, writes request files; supervisor consumes them | Zero new IPC, matches proven `stop.request` pattern, crash-safe (files survive restarts), single process owner | **Chosen** |

Consequence of (c): a `start.request` carries NO arguments — the supervisor respawns only the *declared* `NodeSpec`. HTTP therefore physically cannot inject flags (no mainnet/compat escalation via fleet control). Latency is one tick (≤5s) — acceptable for an operator dashboard.

### D2 — Supervisor publishes fleet state to disk

Supervisor writes `logs/fleet/supervisor_state.json` every tick via the existing `_atomic_write_json` helper: supervisor pid + heartbeat_ts + per-node `{name, strategy, session_id, state, restarts_in_window, backoff_index, restart_due_at, last_exit_code}`. API/frontend never talk to the supervisor process — they read this file (same pattern as session snapshots, same staleness rule via `HEARTBEAT_STALE_S`).

### D3 — Implemented `start.request` semantics

- API writes `logs/sessions/<id>/start.request` (same validation/containment guards as `/stop`). **API-side gate (post-JD fix)**: the endpoint first reads the node's current published state; if it is NOT terminal (STOPPED/HALTED) it returns `409` and does NOT write `start.request` — a start is only meaningful against a stopped node.
- Supervisor tick, for a node in STOPPED or HALTED with `start.request` present: delete `start.request`, clear `gaveup.json` + crash counters/backoff (explicit operator action = fresh ceiling), `start(now)`. `stop.request` is left as-is unless it coexists (stop-wins, below); the API is the one that opportunistically clears a confirmed-stale `stop.request` before writing a fresh `start.request`.
- Precedence: if `stop.request` and `start.request` coexist, **stop wins** (delete start.request, stay STOPPED) — fail-safe.
- **Stale start.request discard (post-JD fix — closes a time-bomb)**: if the supervisor observes `start.request` while the node is NOT terminal (STARTING/RUNNING/RESTARTING/STOPPING), it discards it immediately instead of leaving it for a later terminal transition to consume. Without this, a double-clicked/retried `POST /start` against a live node could deposit an orphan `start.request` that survives silently until the node LATER reaches HALTED via the crash ceiling — at which point the stale file would auto-respawn the node and clear the ceiling with **no fresh operator intent**, defeating the halt fail-safe. The fix is defense-in-depth: the API's 409 (above) is the primary gate, and this supervisor-side discard is a second independent gate that holds even if the API check is bypassed. Regression: `TestStaleStartRequestTimeBomb` in `test_trading_supervisor.py`.
- Nodes not declared to the supervisor cannot be started this way (request ignored; API returns the declared-node list so the UI can grey the button).

### D4 — Supervisor `--hold` flag

Without `--hold`, `run()` exits when all nodes are terminal. The implemented opt-in `--hold` keeps ticking (idle) awaiting `start.request`, so stopping the last node need not end fleet control. Default OFF preserves the non-hold lifecycle.

### D5 — Historical frontend-only alternative (not the shipped scope)

**Option 0 (frontend-only, ~1 session of work)**: a fleet table page over the *existing* endpoints — `GET /sessions` + per-session `POST /stop` / `POST /flatten`. No backend changes at all. You get: grid of all sessions, status, heartbeat age, PnL, Stop/Flatten buttons. You do NOT get: start/restart, declared-vs-running diff, backoff visibility. Given Paso 7 blocks real value anyway, Option 0 may be the rational MVP; the full MVP below adds the start lane.

## Implemented MVP Scope (Phase 1 — full version)

In: fleet state file (D2), `start.request` + `--hold` (D3/D4), `fleet_routes.py` (GET `/api/nautilus/fleet/state`, POST `/api/nautilus/fleet/nodes/{session_id}/start|stop|restart` — stop delegates to the existing stop-file logic), `FleetPage` frontend (table grid reusing `SessionSelector` status badge/colors + `useNautilusSessions` polling pattern; row click links to `NautilusLivePage` detail).

Out (future phases, explicitly NOT in MVP): aggregate PnL/equity charts, live config editing, per-node capital rebalance, alerts/notifications, supervisor as Windows service/daemonization, auto-start of supervisor from API, multi-symbol, unifying the legacy `_legacy` singleton lane with supervised nodes.

### Implemented supervisor-status display

`FleetPage` shows `CHECKING SUPERVISOR` during initial loading and amber
`SUPERVISOR UNKNOWN` when the latest state poll fails. A failed request does
not prove that the supervisor is offline, and a retained online response does
not prove it is still online. A successful subsequent poll restores the normal
`SUPERVISOR ONLINE` / `SUPERVISOR OFFLINE` badge.

Last-known rows and the existing error banner remain visible on poll failure.
This display distinction does not change Start/Stop/Restart availability, HTTP
requests, backend guards, or the meaning of the retained node states.

## Data Flow

    Frontend FleetPage ──poll──▶ GET /api/nautilus/fleet/state
                                      │ reads (read-only)
                                      ▼
              logs/fleet/supervisor_state.json ◀──atomic write, every tick──┐
              logs/sessions/<id>/snapshot.json ◀── node runners             │
                                                                  TradingSupervisor
    Frontend buttons ──▶ POST /fleet/nodes/{id}/start|stop|restart                  ▲
                              │ writes                                      │
                              ▼                                             │
              logs/sessions/<id>/{start,stop}.request ──consumed, 1 tick───┘

## Security

- Mutating fleet endpoints reuse `Depends(require_live_api_token)` + `Depends(require_mainnet_token)` exactly as `/stop`/`/flatten` do. Loopback-binding assumption unchanged.
- **Loopback requirement (same contract as `live_routes`)**: with `RTB_LIVE_API_TOKEN` unset (backward-compatible default) and `BACKEND_HOST=0.0.0.0`, `require_live_api_token` is a no-op — any LAN caller that can reach the port can stop/start/restart a declared node. This is not new exposure introduced by fleet control; it is the exact same documented tradeoff `live_routes` already makes for `/stop`/`/flatten`, extended here. The API MUST stay bound to loopback only in that configuration; set `RTB_LIVE_API_TOKEN` before binding to a non-loopback interface. The D3 time-bomb fix (409 + supervisor discard) already removes the worst residual of this — an unauthenticated caller can no longer silently respawn a node past a HALT via a stale request — but a fresh, authenticated-by-omission `/start` against a currently-STOPPED/HALTED node still respawns it; that authority is what the loopback binding (or the token) protects.
- **Residual intra-tick window (NOT API-reachable)**: a `start.request` written DIRECTLY to disk (out-of-band, bypassing the API) in the tiny window between the supervisor's per-tick stale-discard and a crash-ceiling HALT later in that SAME tick could survive to be consumed at the next tick, clearing the ceiling. This is NOT reachable through the API — the `POST /start` 409 gate reads the fleet state published at the end of the prior tick, which necessarily shows the node non-terminal in that window, so the write is rejected. Exploiting it requires local filesystem write access, which already defeats the file-bus trust model (such an attacker could write `start.request` to a terminal node directly). Documented for completeness; no API-surface exposure.
- `session_id` validated with the same bare-name regex + containment check (`_STRATEGY_NAME_RE`, `is_relative_to`) — reuse, don't reimplement.
- Mainnet gates untouched: `start.request` respawns the declared spec only; the supervisor's `_build_cmd` fidelity guard still strips compat mode; `--real`/`--mainnet-exec` remain CLI-only with the 5-gate chain. Fleet control adds zero new arming surface.

## Implemented File Surfaces (full MVP)

| File | Original action (completed) | Description |
|---|---|---|
| `scripts/trading_supervisor.py` | Modify | Fleet state publisher (D2), `start.request` handling (D3), `--hold` (D4) |
| `backend_nautilus/tests/test_trading_supervisor.py` | Modify | Tests for D2/D3/D4 incl. stop-wins race, halted-clear, hold idle loop |
| `backend_nautilus/api/fleet_routes.py` | Create | Fleet endpoints, mirroring live_routes patterns/guards |
| `backend_nautilus/api/` router registration (where `live_routes` is mounted) | Modify | Mount fleet router (1-2 lines) |
| `frontend/src/pages/FleetPage.tsx` + test | Create | Node grid, status badges, start/stop buttons, style-guide colors |
| `frontend/src/hooks/useFleetState.ts` + test | Create | Clone of `useNautilusSessions` pattern against `/fleet/state` |
| Route/nav registration in frontend | Modify | Add `/fleet` page entry |

## Test Coverage and Manual Checklist

| Layer | What | Approach |
|---|---|---|
| Unit (supervisor) | start.request consume/precedence/halt-clear; state-file schema; --hold | Injected `spawn_fn`/`read_snapshot_fn` + explicit `now`, as existing tests do |
| Unit (API) | fleet_routes auth (token set/unset), invalid session_id, mainnet fail-closed | FastAPI TestClient, mirror live_routes tests |
| Frontend | FleetPage render states, button wiring, throttle | Vitest + Testing Library, existing patterns |
| Manual | end-to-end: supervisor --hold + 2 paper nodes + dashboard start/stop | Operator checklist |

## Threat Matrix (process-integration boundary — applicable)

| Threat | Applicable | Mitigation / RED test |
|---|---|---|
| Arg injection via start command | Applicable | start.request is content-ignored; respawn uses declared spec only. RED: request file with payload → argv unchanged |
| Path traversal in session_id | Applicable | Reuse regex + containment guards. RED: `../`, absolute, `%2e` ids → 400 |
| Unauth start/stop of mainnet node | Applicable | `require_mainnet_token` fail-closed on raw snapshot mode. RED: tokenless start/stop on mode=mainnet snapshot → 403 |
| Start/stop race (concurrent requests) | Applicable | Stop-wins precedence; single consumer (supervisor tick). RED: both files present → node stays STOPPED |
| Dual process ownership | Applicable | API never spawns supervised nodes; legacy `/start` singleton lane documented as separate, untouched |
| Shell interpretation | N/A | `Popen` list-argv, `shell=False` (existing) |

## Historical Effort Estimates (not pending work)

| Phase | Content | Estimate |
|---|---|---|
| Option 0 | Frontend-only fleet table over existing endpoints | ~1 session, ~300-500 changed lines |
| Phase 1a | Supervisor D2+D3+D4 + tests | ~1-2 sessions, ~400-600 lines → own PR |
| Phase 1b | fleet_routes + tests | ~1 session, ~300-500 lines → own PR |
| Phase 1c | FleetPage + hook + tests | ~1-2 sessions, ~400-600 lines → own PR |
| **Full MVP total** | | **~4-6 sessions, ~1.2-1.7k changed lines — exceeds the 400-line review budget ⇒ chained PRs mandatory** |
| Phase 2+ (deferred) | PnL aggregation, alerts, config edit, daemonization | Not estimated; do not start before Paso 7 yields a validated strategy |

## Implemented Decisions and Remaining Limits

- **Shipped scope**: full Phase 1 MVP, not Option 0. Do not schedule the page, hook or fleet endpoints as missing work.
- **Implemented default**: `--hold` is OFF; operators opt in when terminal nodes must remain restartable.
- **Implemented override**: a consumed `start.request` on a HALTED node clears the crash ceiling under D3's state and stop-wins guards.
- **Not solved here**: supervisor still must be launched manually from a terminal (CLI). Auto-starting it from the API is deferred (ownership rabbit hole).
- **Legacy singleton lane** (`/start`, `_legacy`) remains a second, differently-owned lane. Unification deferred; fleet controls target supervisor-declared nodes; use `SessionSelector` for the separate singleton lane.
