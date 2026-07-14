"""API endpoints for the multi-bot fleet control dashboard (Paso 11 MVP).

Design: docs/MULTIBOT_FLEET_DASHBOARD_DESIGN.md (D1-D5).

Control architecture (D1, option c — chosen): ``scripts/trading_supervisor.py``
stays the SOLE process owner. This module is a stateless file-bus client: it
READS ``logs/fleet/supervisor_state.json`` (published by the supervisor every
tick, see design D2) and WRITES request files under
``logs/sessions/<id>/{start,stop}.request`` (design D3) — the exact same
pattern ``live_routes.py`` already uses for ``/stop``/``/flatten``. There is
NO new IPC, NO daemon, and this module NEVER spawns or kills a supervised
node process directly.

Routes:
- GET  /api/nautilus/fleet/state
      Returns the raw fleet state published by the supervisor (declared
      nodes + per-node state), or ``{"status": "offline"}`` if the file is
      absent/stale (same staleness rule as live_routes, via
      ``HEARTBEAT_STALE_S``) — a stale file means the supervisor process
      itself is not ticking, not that any individual node is down.

- GET  /api/nautilus/fleet/nodes
      Convenience alias: returns just the declared node list (``nodes`` key
      of the state above), or an empty list if the supervisor is offline.

- POST /api/nautilus/fleet/nodes/{session_id}/start
      Writes ``logs/sessions/<session_id>/start.request``. Content-ignored
      by the supervisor — it always respawns the DECLARED ``NodeSpec`` only,
      so this endpoint physically cannot inject flags or arm mainnet/compat
      execution. 404 if ``session_id`` is not among the declared nodes in
      the fleet state file (or the supervisor is offline — nothing to
      start). 409 if the node's last-published state is NOT terminal
      (STOPPED/HALTED) — closes a stale-start-request time-bomb: a
      start.request written against a live node used to sit unconsumed
      until a LATER crash-ceiling HALT, which would then auto-respawn the
      node and silently clear the halt with no fresh operator intent. The
      supervisor mirrors this by discarding any start.request it observes
      while the node is non-terminal (defense in depth). Only after
      confirming the node is terminal does this endpoint clear a stale
      ``stop.request`` (safe here — a stop written seconds ago and still
      in-flight would not yet show as terminal, so it is caught by the 409
      instead) so an explicit start is not silently discarded by the
      stop-wins precedence (D3) from a PRIOR, already-processed stop.

- POST /api/nautilus/fleet/nodes/{session_id}/stop
      Writes ``logs/sessions/<session_id>/stop.request`` — identical
      behaviour/idempotency to ``live_routes.stop_paper_session`` for a
      per-session id. Delegates to the existing stop-file mechanism; no new
      logic.

- POST /api/nautilus/fleet/nodes/{session_id}/restart
      Convenience action, NOT a new supervisor primitive: if the node is
      already terminal (STOPPED/HALTED) this is equivalent to /start. If the
      node is live, it writes stop.request and then bounded-polls the fleet
      state file (a few seconds, several ticks) for the node to reach
      STOPPED before writing start.request — because design D3's stop-wins
      precedence means writing both request files simultaneously would
      leave the node stopped forever. If the node has not reached STOPPED
      within the poll window, returns ``{"status": "stop_requested", ...}``
      (HTTP 202) WITHOUT writing start.request — the operator can retry
      /start explicitly once the node shows STOPPED. This keeps the
      supervisor's file-bus contract (D3) completely unmodified.

Auth: mutating endpoints (start/stop/restart) reuse the EXACT SAME
dependencies as live_routes — `require_live_api_token` (opt-in via
`RTB_LIVE_API_TOKEN`) and `require_mainnet_token` (fail-closed for a
mainnet-mode session, resolved from the session's own snapshot.json, not
from this module). `session_id` is validated with the same bare-name regex
and containment check `live_routes` uses (`_STRATEGY_NAME_RE`) — imported,
not reimplemented.

LOOPBACK REQUIREMENT (same contract as live_routes — read before deploying):
when `RTB_LIVE_API_TOKEN` is unset (the backward-compatible default),
`require_live_api_token` is a no-op and these fleet endpoints — like
live_routes' /start /stop /flatten — grant stop/start/restart authority to
ANY caller that can reach the port. `BACKEND_HOST=0.0.0.0` combined with an
unset token means any LAN caller can respawn/stop a declared node. The API
MUST stay bound to loopback only in that configuration; set
`RTB_LIVE_API_TOKEN` before binding to a non-loopback interface. This is
not a new exposure introduced by fleet control — it is the exact same
documented tradeoff live_routes already makes, extended here.

Mainnet safety: fleet control adds ZERO new arming surface. A start.request
respawns only the declared spec; the supervisor's `_build_cmd` fidelity
guard still strips `--execution-mode compat_fixed_slippage`; `--real`/
`--mainnet-exec` remain CLI-only, gated by the existing 5-gate chain
(`assert_mainnet_safe` + confirm-token + dry_run at the runner call site).
Nothing in this module can add or forward execution flags.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from backend_nautilus.heartbeat_contract import HEARTBEAT_STALE_S
from backend_nautilus.api.live_routes import (
    _STRATEGY_NAME_RE,
    require_live_api_token,
    require_mainnet_token,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# ── Constants ──────────────────────────────────────────────────────────────────

_PROJECT_ROOT = Path(__file__).parent.parent.parent  # RTB-Flow-v1.0/
_FLEET_STATE_FILE = _PROJECT_ROOT / "logs" / "fleet" / "supervisor_state.json"
_SESSIONS_DIR = _PROJECT_ROOT / "logs" / "sessions"
_HEARTBEAT_STALE_S = HEARTBEAT_STALE_S

# Bounded poll window for POST /restart's stop-then-start sequencing.
# TICK_INTERVAL_S in trading_supervisor.py is 5s; worst-case stop latency is
# GRACEFUL_STOP_TIMEOUT_S (10s) plus up to one more 5s tick before the
# STOPPED transition is observed/published — a 12s window could spuriously
# time out a healthy restart. Sized with headroom above that worst case.
_RESTART_POLL_TIMEOUT_S = 18.0
_RESTART_POLL_INTERVAL_S = 0.5

_OFFLINE_RESPONSE = {"status": "offline", "nodes": []}


# ── Helpers ────────────────────────────────────────────────────────────────────

def _read_fleet_state() -> Optional[dict]:
    """Read and parse the fleet state file. Returns None on any error/absence."""
    try:
        if not _FLEET_STATE_FILE.exists():
            return None
        with open(_FLEET_STATE_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as exc:
        logger.debug("Could not read fleet state at %s: %s", _FLEET_STATE_FILE, exc)
        return None


def _fleet_state_is_fresh(state: dict) -> bool:
    """Return True when the supervisor's own heartbeat is recent.

    ``heartbeat_ts`` is written as wall-clock seconds (``time.time()``) by
    ``TradingSupervisor.write_fleet_state`` — unlike the per-session
    snapshot's millisecond ``heartbeat_ts``, no unit conversion is needed
    here. Staleness means the supervisor PROCESS is not ticking (crashed,
    killed, or never started) — individual node state may still be stale by
    extension, but this check is about the publisher, not one node.
    """
    hb = state.get("heartbeat_ts")
    if hb is None:
        return False
    try:
        return (time.time() - float(hb)) < _HEARTBEAT_STALE_S
    except (TypeError, ValueError):
        return False


def _get_fleet_state_response() -> dict:
    """Build the GET /state response: offline sentinel or the live payload."""
    state = _read_fleet_state()
    if state is None or not _fleet_state_is_fresh(state):
        return _OFFLINE_RESPONSE
    return state


def _validate_session_id(session_id: str) -> None:
    """Raise HTTPException(400) for a session_id outside the bare-name contract.

    Mirrors the exact guard `live_routes` uses for /stop, /flatten,
    /sessions/{id}/state — same regex, same containment check.
    """
    if not _STRATEGY_NAME_RE.fullmatch(session_id):
        raise HTTPException(status_code=400, detail="invalid session_id")
    candidate = _SESSIONS_DIR / session_id
    if not candidate.resolve().is_relative_to(_SESSIONS_DIR.resolve()):
        raise HTTPException(status_code=400, detail="invalid session_id")


def _find_declared_node(state: dict, session_id: str) -> Optional[dict]:
    """Return the declared-node dict for `session_id`, or None if not declared."""
    for node in state.get("nodes", []):
        if node.get("session_id") == session_id:
            return node
    return None


def _require_declared_node(session_id: str) -> dict:
    """Return the declared node dict, or raise 404/503 if unavailable.

    A node can only be started/restarted via fleet control if it is
    DECLARED to a currently-running supervisor (design D3: "Nodes not
    declared to the supervisor cannot be started this way"). This is what
    prevents fleet control from ever spawning an arbitrary strategy that was
    never wired into the supervisor's NodeSpec list.
    """
    state = _read_fleet_state()
    if state is None or not _fleet_state_is_fresh(state):
        raise HTTPException(
            status_code=503,
            detail=(
                "fleet supervisor is not running/publishing state — start "
                "scripts/trading_supervisor.py (with --hold to allow "
                "restarts after all-terminal) before using fleet control"
            ),
        )
    node = _find_declared_node(state, session_id)
    if node is None:
        raise HTTPException(
            status_code=404,
            detail=f"session_id '{session_id}' is not a declared fleet node",
        )
    return node


def _stop_file_path(session_id: str) -> Path:
    return _SESSIONS_DIR / session_id / "stop.request"


def _start_file_path(session_id: str) -> Path:
    return _SESSIONS_DIR / session_id / "start.request"


def _write_request_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# ── REST endpoints ─────────────────────────────────────────────────────────────

@router.get("/api/nautilus/fleet/state")
async def get_fleet_state() -> dict:
    """Return the raw fleet state published by the supervisor (design D2).

    ``{"status": "offline", "nodes": []}`` when the supervisor is not
    running/ticking (file absent or stale heartbeat) — this is about the
    SUPERVISOR process, not any individual node (a node's own state, e.g.
    HALTED, is a normal entry inside a fresh fleet state).
    """
    return _get_fleet_state_response()


@router.get("/api/nautilus/fleet/nodes")
async def list_fleet_nodes() -> dict:
    """Convenience alias: just the declared node list.

    Returns ``{"nodes": [...]}``. Empty list when the supervisor is offline
    so the UI can render "no fleet running" instead of erroring.
    """
    state = _get_fleet_state_response()
    if state.get("status") == "offline":
        return {"nodes": []}
    return {"nodes": state.get("nodes", [])}


@router.post(
    "/api/nautilus/fleet/nodes/{session_id}/start",
    dependencies=[Depends(require_live_api_token), Depends(require_mainnet_token)],
)
async def start_fleet_node(session_id: str) -> dict:
    """Write ``start.request`` to respawn a declared STOPPED/HALTED node.

    Content-ignored by the supervisor: the respawn always uses the DECLARED
    ``NodeSpec`` (strategy/session_id/extra_args as configured on the
    supervisor's command line/config file) — this endpoint cannot pass any
    flags, and in particular cannot arm mainnet/compat execution.

    404 if `session_id` is not declared to a currently-publishing supervisor.
    409 if the node's last-published state is NOT terminal (STOPPED/HALTED)
    — a start is only meaningful against a stopped node; writing
    start.request against a live node would otherwise deposit an orphan
    request that a LATER crash-ceiling HALT could auto-consume with no
    fresh operator intent (time-bomb — closed here as one half of a
    defense-in-depth fix paired with the supervisor discarding any
    start.request it observes while non-terminal).

    Because the node is confirmed terminal (STOPPED/HALTED) from this same
    fresh read, any coexisting `stop.request` is guaranteed to be a PRIOR,
    already-fully-processed stop (a stop written seconds ago, still
    in-flight, would not yet show as STOPPED/HALTED in the published fleet
    state — that request would be rejected by the 409 above instead). It is
    therefore safe to clear it here so the explicit start request is not
    discarded by the stop-wins precedence (D3).
    """
    _validate_session_id(session_id)
    node = _require_declared_node(session_id)  # 503/404 as applicable

    node_state = node.get("state")
    if node_state not in ("STOPPED", "HALTED"):
        raise HTTPException(
            status_code=409,
            detail=(
                f"node '{session_id}' is not stopped (state={node_state!r}) — "
                "nothing to start; stop it first"
            ),
        )

    stop_path = _stop_file_path(session_id)
    if stop_path.exists():
        try:
            stop_path.unlink()
            logger.info(
                "Fleet start: cleared stale stop.request for '%s' before "
                "writing start.request", session_id,
            )
        except Exception as exc:
            # A coexisting stop.request we cannot clear would be honored by the
            # supervisor's stop-wins precedence (D3) and SILENTLY discard the
            # start. Do NOT return a misleading "start_requested" — fail loudly
            # (503) so the operator knows the start would not take effect.
            logger.error(
                "Fleet start: could not clear stop.request for '%s': %s", session_id, exc
            )
            raise HTTPException(
                status_code=503,
                detail=(
                    f"a pending stop.request for '{session_id}' could not be "
                    f"cleared ({exc}); start would be discarded by stop-wins — retry"
                ),
            )

    try:
        _write_request_file(_start_file_path(session_id), "start")
    except Exception as exc:
        logger.error("Fleet start: could not write start.request for '%s': %s", session_id, exc)
        raise HTTPException(status_code=500, detail=f"could not write start.request: {exc}")

    logger.info("Fleet start.request written for session_id='%s'", session_id)
    return {"status": "start_requested", "session_id": session_id}


@router.post(
    "/api/nautilus/fleet/nodes/{session_id}/stop",
    dependencies=[Depends(require_live_api_token), Depends(require_mainnet_token)],
)
async def stop_fleet_node(session_id: str) -> dict:
    """Write ``stop.request`` for a declared node — delegates to the existing
    stop-file mechanism (identical semantics to `live_routes.stop_paper_session`
    for a per-session id).

    Idempotent: ``{"status": "not_running"}`` if there is no evidence this
    session ever existed on disk (directory absent). Does not require the
    supervisor to currently be publishing fresh state — a stop request is
    always safe to write even against a stale/offline fleet state file (the
    supervisor will consume it on its next tick once it resumes).
    """
    _validate_session_id(session_id)

    session_dir = _SESSIONS_DIR / session_id
    if not session_dir.exists():
        return {"status": "not_running", "session_id": session_id}

    try:
        _write_request_file(_stop_file_path(session_id), "stop")
    except Exception as exc:
        logger.error("Fleet stop: could not write stop.request for '%s': %s", session_id, exc)
        raise HTTPException(status_code=500, detail=f"could not write stop.request: {exc}")

    logger.info("Fleet stop.request written for session_id='%s'", session_id)
    return {"status": "stop_requested", "session_id": session_id}


def _node_state_from_fleet(session_id: str) -> Optional[str]:
    """Best-effort read of a declared node's current state string, or None."""
    state = _read_fleet_state()
    if state is None:
        return None
    node = _find_declared_node(state, session_id)
    if node is None:
        return None
    return node.get("state")


@router.post(
    "/api/nautilus/fleet/nodes/{session_id}/restart",
    dependencies=[Depends(require_live_api_token), Depends(require_mainnet_token)],
)
async def restart_fleet_node(session_id: str) -> dict:
    """Convenience restart: stop a live node, then start it once it reaches STOPPED.

    NOT a new supervisor primitive — this endpoint sequences the existing
    start/stop request files from the API side because design D3's
    stop-wins precedence means writing both simultaneously would leave the
    node stopped forever (by design, for fail-safe intentional-stop
    protection). The supervisor's file-bus contract is untouched.

    - If the node is already STOPPED/HALTED: equivalent to POST .../start.
    - If the node is live: writes stop.request, then bounded-polls (up to
      ``_RESTART_POLL_TIMEOUT_S`` seconds, ``_RESTART_POLL_INTERVAL_S`` step)
      the fleet state file for STOPPED. On success, clears stop.request and
      writes start.request. On timeout, returns ``{"status":
      "stop_requested", ...}`` WITHOUT writing start.request — retry /start
      explicitly once the node shows STOPPED.
    """
    _validate_session_id(session_id)
    _require_declared_node(session_id)  # 503/404 as applicable

    current_state = _node_state_from_fleet(session_id)
    if current_state in ("STOPPED", "HALTED", None):
        return await start_fleet_node(session_id)

    try:
        _write_request_file(_stop_file_path(session_id), "stop")
    except Exception as exc:
        logger.error("Fleet restart: could not write stop.request for '%s': %s", session_id, exc)
        raise HTTPException(status_code=500, detail=f"could not write stop.request: {exc}")

    deadline = time.time() + _RESTART_POLL_TIMEOUT_S
    while time.time() < deadline:
        await asyncio.sleep(_RESTART_POLL_INTERVAL_S)
        if _node_state_from_fleet(session_id) == "STOPPED":
            result = await start_fleet_node(session_id)
            result["restarted"] = True
            return result

    logger.warning(
        "Fleet restart: '%s' did not reach STOPPED within %.1fs — stop.request "
        "written, start.request NOT written; retry /start once stopped",
        session_id, _RESTART_POLL_TIMEOUT_S,
    )
    return JSONResponse(
        status_code=202,
        content={
            "status": "stop_requested",
            "session_id": session_id,
            "detail": (
                "node did not reach STOPPED within the poll window; "
                "retry POST /start once GET /state shows STOPPED"
            ),
        },
    )
