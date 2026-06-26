"""API endpoints for Nautilus live paper trading monitor.

Routes:
- GET  /api/nautilus/live/state
      Returns current live_state_snapshot.json or {"status": "offline"} if the
      motor is not running (file absent or unreadable).

- GET  /api/nautilus/live/sessions
      Discover all running/halted sessions: scans logs/sessions/*/snapshot.json
      (per-session, PR2b) AND the legacy singleton snapshot (id="_legacy").
      Returns a lightweight list: session_id, strategy, status, heartbeat_ts,
      fresh, capital, pnl_pct, position.

- GET  /api/nautilus/live/sessions/{session_id}/state
      Full snapshot for one session. For session_id="_legacy" reads the
      singleton. Mirrors the shape of /live/state so NautilusLivePanel renders
      unchanged.

- WS   /ws/nautilus/live
      WebSocket: polls the snapshot file every 500ms, pushes updates when the
      file mtime changes. Handles WebSocketDisconnect and asyncio.CancelledError
      cleanly to avoid zombie coroutines.

- GET  /api/nautilus/live/strategies
      Lists available strategy YAML base-names from backend/signals/strategies/,
      sorted by modification time descending (newest first). No subprocess spawned.

- POST /api/nautilus/live/start
      Spawn a paper-only .venv-nautilus subprocess for the given strategy.
      Body: {strategy: str, capital?: float, leverage?: int}
      Safety boundary: args built here NEVER contain --testnet or --testnet-exec.
      Paper start ALWAYS appends --execution-mode nautilus_trade_fill (native
      Sandbox/SimulatedExchange path, matching LiveConfig default and CLI
      default). This is the explicit declaration/enforcement for paper native
      (nautilus-paper-native-same-path). The flag appears in argv, ps, and logs.

- POST /api/nautilus/live/stop
      Write the stop-file (logs/live_paper_stop.request). The runner's
      _StopFileWatcherThread detects it and triggers node.stop() for graceful
      shutdown (node.stop -> _save_state -> recorder.flush -> dispose).
      NOTE: targets the legacy singleton stop-file only. A node launched with
      --session-id watches logs/sessions/<id>/stop.request instead, so it is
      NOT stoppable via this endpoint — the trading supervisor (PR2b) owns
      per-session stop signalling.

Path resolution uses Path(__file__).parent to anchor to the project root
regardless of cwd at uvicorn launch — same pattern as backtest_routes.py.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, field_validator

# Bare strategy name: must START with an alphanumeric, then letters/digits/_/./-.
# Leading-alphanumeric requirement blocks dash-prefixed names (e.g. "--testnet")
# that would otherwise be parsed as a flag by the runner's argparse. Also blocks
# path separators and spaces — defends against traversal and arg-shape surprises.
_STRATEGY_NAME_RE = re.compile(r"^[A-Za-z0-9][\w.-]*$")

logger = logging.getLogger(__name__)

router = APIRouter()

# ── Constants ──────────────────────────────────────────────────────────────────

_PROJECT_ROOT = Path(__file__).parent.parent.parent  # RTB-Flow-v1.0/
_SNAPSHOT_FILE = _PROJECT_ROOT / "logs" / "live_state_snapshot.json"
_STOP_FILE = _PROJECT_ROOT / "logs" / "live_paper_stop.request"
_SESSION_LOG = _PROJECT_ROOT / "logs" / "live_paper_session.log"
_STRATEGIES_DIR = _PROJECT_ROOT / "backend" / "signals" / "strategies"
_SESSIONS_DIR = _PROJECT_ROOT / "logs" / "sessions"  # per-session dirs (PR2b)
_POLL_INTERVAL_S = 0.5
_HEARTBEAT_STALE_S = 6.0  # seconds; publisher writes every 0.5s, so 6s detects dead orphan

_OFFLINE_RESPONSE = {"status": "offline"}

# ── Module-level session state (single-session guard) ─────────────────────────
# These are set by /start and cleared by the watcher task when the process exits.
# After a backend restart, these are None — orphan detection falls back to snapshot.

_paper_process: Optional[subprocess.Popen] = None
_paper_pid: Optional[int] = None
_paper_strategy: Optional[str] = None
_paper_started_ts: Optional[float] = None


# ── Pydantic models ────────────────────────────────────────────────────────────

class StartPaperBody(BaseModel):
    """Request body for POST /api/nautilus/live/start."""

    strategy: str
    capital: Optional[float] = None
    leverage: Optional[int] = None

    @field_validator("strategy")
    @classmethod
    def _validate_strategy(cls, v: str) -> str:
        """Reject empty or non-bare-name strategy values (path traversal / odd args)."""
        if not v or not _STRATEGY_NAME_RE.match(v):
            raise ValueError(
                "strategy must be a bare YAML name "
                "([A-Za-z0-9_.-], no path separators or spaces)"
            )
        return v


# ── Helpers ────────────────────────────────────────────────────────────────────

def _get_mtime(path: Path) -> float:
    """Return file mtime in seconds, or 0.0 if file absent/unreadable."""
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _read_snapshot(path: Optional[Path] = None) -> dict:
    """Read and parse a snapshot file. Returns offline sentinel on any error.

    Args:
        path: Snapshot file to read. Defaults to the legacy singleton
              ``_SNAPSHOT_FILE`` when None.
    """
    p = path if path is not None else _SNAPSHOT_FILE
    try:
        if not p.exists():
            return _OFFLINE_RESPONSE
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        logger.debug("Could not read snapshot at %s: %s", p, exc)
        return _OFFLINE_RESPONSE


def _snapshot_mtime() -> float:
    """Return legacy singleton snapshot mtime (backward-compat for WS endpoint)."""
    return _get_mtime(_SNAPSHOT_FILE)


def _snapshot_is_fresh(snapshot: dict, path: Optional[Path] = None) -> bool:
    """Return True only if the snapshot is a RUNNING session with a recent heartbeat.

    A snapshot file persists on disk after a session dies (crash, kill, or a
    shutdown that did not flip status to "offline"). Without a freshness check
    the consumer paths (WS, /state) would serve that orphan file as if it were
    live — showing frozen data behind a green LIVE badge. We treat a snapshot as
    live only when:
      - status == "running", AND
      - the heartbeat is recent (publisher writes every ~0.5s; > _HEARTBEAT_STALE_S
        without an update means the session is dead/stalled).

    Heartbeat source preference: explicit ``heartbeat_ts`` field (sim/wall ms);
    falls back to the file mtime when the field is absent.

    Args:
        snapshot: Parsed snapshot dict.
        path: Snapshot file path used for the mtime fallback. Defaults to the
              legacy singleton ``_SNAPSHOT_FILE`` when None.
    """
    if snapshot.get("status") != "running":
        return False
    hb = snapshot.get("heartbeat_ts")
    if hb is not None:
        try:
            return (time.time() - float(hb) / 1000.0) < _HEARTBEAT_STALE_S
        except (TypeError, ValueError):
            pass
    # Fallback: no heartbeat field — use file mtime as the freshness signal.
    p = path if path is not None else _SNAPSHOT_FILE
    mtime = _get_mtime(p)
    return mtime > 0.0 and (time.time() - mtime) < _HEARTBEAT_STALE_S


def _discover_sessions() -> list:
    """Discover all tracked sessions and return lightweight summary dicts.

    Scans two sources:
    1. ``logs/sessions/*/snapshot.json`` — per-session nodes (PR2b trading supervisor).
       A ``gaveup.json`` sibling marks a node that hit its restart ceiling (halted).
    2. ``logs/live_state_snapshot.json`` — legacy singleton (API-launched via /start).
       Exposed as session_id="_legacy".

    Both sources are included when present so the frontend can show all running
    nodes regardless of how they were started.

    Returns a list of dicts:
        {session_id, strategy, status ("running"|"halted"|"offline"),
         heartbeat_ts, fresh, capital, pnl_pct, position}
    """
    sessions = []

    # 1. Per-session snapshots / halt markers (PR2b: logs/sessions/<id>/...)
    if _SESSIONS_DIR.exists():
        session_dirs = {
            path.parent
            for path in list(_SESSIONS_DIR.glob("*/snapshot.json"))
            + list(_SESSIONS_DIR.glob("*/gaveup.json"))
        }
        for session_dir in sorted(session_dirs):
            session_id = session_dir.name
            snap_path = session_dir / "snapshot.json"
            gaveup_path = session_dir / "gaveup.json"
            snapshot = _read_snapshot(snap_path)
            gaveup = _read_snapshot(gaveup_path) if gaveup_path.exists() else {}
            fresh = _snapshot_is_fresh(snapshot, snap_path)
            # A fresh running snapshot from a new spawn wins over an old halt marker.
            halted = gaveup_path.exists() and not fresh

            if halted:
                status = "halted"
            elif fresh:
                status = "running"
            else:
                status = "offline"

            sessions.append({
                "session_id": str(gaveup.get("session_id") or session_id),
                "strategy": snapshot.get("strategy") or gaveup.get("strategy") or session_id,
                "status": status,
                "heartbeat_ts": snapshot.get("heartbeat_ts"),
                "fresh": fresh and not halted,
                "capital": snapshot.get("capital"),
                "pnl_pct": snapshot.get("pnl_pct"),
                "position": snapshot.get("position"),
            })

    # 2. Legacy singleton (logs/live_state_snapshot.json) → id="_legacy"
    if _SNAPSHOT_FILE.exists():
        snapshot = _read_snapshot()
        fresh = _snapshot_is_fresh(snapshot)
        status = "running" if fresh else "offline"
        sessions.append({
            "session_id": "_legacy",
            "strategy": snapshot.get("strategy", "legacy"),
            "status": status,
            "heartbeat_ts": snapshot.get("heartbeat_ts"),
            "fresh": fresh,
            "capital": snapshot.get("capital"),
            "pnl_pct": snapshot.get("pnl_pct"),
            "position": snapshot.get("position"),
        })

    return sessions


def _get_paper_venv_python() -> str:
    """Resolve the .venv-nautilus Python executable from NAUTILUS_VENV_PATH.

    Raises HTTPException(400) if not configured or the executable does not exist
    on disk. NEVER falls back to sys.executable — venv isolation is mandatory.
    """
    import backend.config as _cfg  # lazy import to avoid circular at module load
    venv_path: str = _cfg.NAUTILUS_VENV_PATH or os.environ.get("NAUTILUS_VENV_PATH", "")
    if not venv_path:
        raise HTTPException(
            status_code=400,
            detail=(
                "Nautilus engine unavailable: NAUTILUS_VENV_PATH is not configured. "
                "Set NAUTILUS_VENV_PATH in .env pointing to the .venv-nautilus python executable."
            ),
        )
    if not os.path.isfile(venv_path):
        raise HTTPException(
            status_code=400,
            detail=(
                f"Nautilus engine unavailable: NAUTILUS_VENV_PATH executable not found: {venv_path}"
            ),
        )
    return venv_path


def _session_is_live() -> bool:
    """Return True if a paper session appears to be running.

    Checks two sources in order:
    1. Module-level Popen (in-process, cleared on exit by the watcher task).
    2. Snapshot file: status==running with a recent heartbeat (orphan-on-restart
       detection after backend restart when _paper_process is None).
    """
    global _paper_process

    # In-process check: owned Popen still alive
    if _paper_process is not None:
        if _paper_process.poll() is None:
            return True
        # Process exited but watcher hasn't cleared yet — clear stale reference
        _paper_process = None

    # Snapshot check: orphan session running after backend restart. Reuses the
    # shared freshness rule so start-guard and serve-paths never disagree.
    try:
        if _snapshot_is_fresh(_read_snapshot()):
            return True
    except Exception:
        pass

    return False


async def _watch_paper_process(proc: subprocess.Popen) -> None:
    """Await subprocess exit and clear module-level session state.

    Launched as an asyncio task by /start. Blocks on proc.wait() in a thread
    pool so the event loop is not blocked. After exit, clears all session state
    and removes any leftover stop-file (idempotent).
    """
    global _paper_process, _paper_pid, _paper_strategy, _paper_started_ts
    try:
        await asyncio.to_thread(proc.wait)
    except Exception as exc:
        logger.debug("Paper process watcher error: %s", exc)
    finally:
        _paper_process = None
        _paper_pid = None
        _paper_strategy = None
        _paper_started_ts = None
        try:
            if _STOP_FILE.exists():
                _STOP_FILE.unlink()
        except Exception:
            pass
        logger.info("Paper session ended — module state cleared.")


# ── REST endpoints ─────────────────────────────────────────────────────────────

@router.get("/api/nautilus/live/state")
async def get_live_state() -> dict:
    """Return the latest live engine snapshot, or {"status": "offline"}.

    A stale/orphan snapshot (status "running" but heartbeat too old) is reported
    as offline so the UI never shows frozen data behind a live badge.
    """
    snapshot = _read_snapshot()
    if snapshot.get("status") == "running" and not _snapshot_is_fresh(snapshot):
        return _OFFLINE_RESPONSE
    return snapshot


@router.get("/api/nautilus/live/sessions")
async def list_sessions() -> list:
    """Discover all tracked sessions and return lightweight summaries.

    Scans both per-session snapshot dirs (PR2b) and the legacy singleton
    (API-launched via /start). Each entry carries:
        session_id, strategy, status ("running"|"halted"|"offline"),
        heartbeat_ts, fresh (bool), capital, pnl_pct, position (or null).

    Intended for a ≤4 Hz poll from the frontend session selector.
    """
    return _discover_sessions()


@router.get("/api/nautilus/live/sessions/{session_id}/state")
async def get_session_state(session_id: str) -> dict:
    """Return the full snapshot for one session.

    Mirrors the shape of GET /api/nautilus/live/state so the existing
    NautilusLivePanel can render the per-session detail unchanged.

    Args:
        session_id: A per-session ID (e.g. "momentum_long_20260623_091500") or
                    "_legacy" for the API-launched singleton snapshot.

    Returns {"status": "offline"} when the snapshot is absent or stale.
    """
    if session_id == "_legacy":
        snapshot = _read_snapshot()
        if snapshot.get("status") == "running" and not _snapshot_is_fresh(snapshot):
            return _OFFLINE_RESPONSE
        return snapshot

    # Validate session_id: must match the bare-name regex used for strategy names.
    # This rejects leading dots, path separators, percent-encoded sequences, spaces,
    # and any char outside [A-Za-z0-9_.-].  The regex intentionally mirrors
    # _STRATEGY_NAME_RE (which guards /start) to enforce a consistent naming contract.
    if not _STRATEGY_NAME_RE.match(session_id):
        raise HTTPException(status_code=400, detail="invalid session_id")

    snap_path = _SESSIONS_DIR / session_id / "snapshot.json"

    # Defense-in-depth: even if the regex charset were widened in the future, ensure
    # the resolved path stays inside the sessions directory.
    if not snap_path.resolve().is_relative_to(_SESSIONS_DIR.resolve()):
        raise HTTPException(status_code=400, detail="invalid session_id")

    snapshot = _read_snapshot(snap_path)
    if snapshot.get("status") == "running" and not _snapshot_is_fresh(snapshot, snap_path):
        return _OFFLINE_RESPONSE
    return snapshot


@router.get("/api/nautilus/live/strategies")
async def list_strategies() -> dict:
    """List available strategy YAML base-names sorted by mtime descending (newest first).

    Does not spawn a subprocess or import nautilus code.
    Returns: {"strategies": ["newest.yaml", "older.yaml", ...]}
    """
    try:
        yaml_files = list(_STRATEGIES_DIR.glob("*.yaml"))
        yaml_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        # FIX #5: return bare names (stem) so the /start endpoint receives
        # "strategy_name" not "strategy_name.yaml". The runner's _find_strategy_file
        # appends ".yaml" itself — a name with extension would produce "foo.yaml.yaml".
        return {"strategies": [p.stem for p in yaml_files]}
    except Exception as exc:
        logger.warning("Could not list strategies: %s", exc)
        return {"strategies": []}


@router.post("/api/nautilus/live/start")
async def start_paper_session(body: StartPaperBody) -> dict:
    """Spawn a paper-only .venv-nautilus subprocess for the given strategy.

    SAFETY BOUNDARY: the cmd array built here NEVER contains --testnet or
    --testnet-exec. This is the ONLY place args are constructed for the runner.
    No branch in this function may add testnet flags.

    Sequence:
      1. Validate NAUTILUS_VENV_PATH (HTTP 400 before any spawn if missing).
      2. Single-session guard (HTTP 409 if already live).
      3. Delete stale stop-file — only AFTER the 409 guard, so a /stop racing a
         /start cannot have its stop-file wiped while a session keeps running.
      4. Build args (paper-only, no testnet flags).
      5. Popen with dedicated log file.
      6. Store session state; launch watcher task.

    Returns: {status: "started", pid: int, strategy: str}
    """
    global _paper_process, _paper_pid, _paper_strategy, _paper_started_ts

    # 1. Validate venv (HTTP 400 raised here if not configured — no Popen yet)
    venv_python = _get_paper_venv_python()

    # 2. Single-session guard (HTTP 409 if already live).
    #    MUST run BEFORE deleting the stop-file: deleting it earlier would race a
    #    just-issued /stop and silently keep the running session alive.
    if _session_is_live():
        raise HTTPException(
            status_code=409,
            detail=(
                "A paper session is already running. "
                "Stop it first via POST /api/nautilus/live/stop."
            ),
        )

    # 3. Delete stale stop-file (only now that we KNOW no session is live) so a
    #    leftover file from a crashed session does not shut down the new one.
    try:
        if _STOP_FILE.exists():
            _STOP_FILE.unlink()
            logger.info("Deleted stale stop-file before starting new paper session.")
    except Exception as exc:
        logger.warning("Could not remove stale stop-file: %s", exc)

    # 4. Build subprocess args
    # SAFETY BOUNDARY: --testnet and --testnet-exec are NEVER appended here.
    # This is the one and only place the runner command is constructed.
    # Paper ALWAYS forces --execution-mode nautilus_trade_fill (native Sandbox path)
    # per nautilus-paper-native-same-path SDD. This makes the flag visible in
    # ps, session.log, and operator view; matches LiveConfig default + CLI.
    cmd = [
        venv_python,
        str(_PROJECT_ROOT / "scripts" / "run_live_nautilus.py"),
        "--strategy", body.strategy,
    ]
    if body.capital is not None:
        cmd += ["--capital", str(body.capital)]
    if body.leverage is not None:
        cmd += ["--leverage", str(body.leverage)]
    cmd += ["--execution-mode", "nautilus_trade_fill"]

    # 5. Open dedicated session log and spawn
    _SESSION_LOG.parent.mkdir(parents=True, exist_ok=True)
    try:
        fh = open(str(_SESSION_LOG), "w", encoding="utf-8", buffering=1)
    except OSError:
        fh = None

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(_PROJECT_ROOT),
            stdout=fh if fh is not None else subprocess.DEVNULL,
            stderr=fh if fh is not None else subprocess.DEVNULL,
        )
        if fh is not None:
            fh.close()
    except Exception as exc:
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
        logger.error("Failed to spawn paper session: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to spawn paper session: {exc}")

    # 6. Store session state and launch background watcher task
    _paper_process = proc
    _paper_pid = proc.pid
    _paper_strategy = body.strategy
    _paper_started_ts = time.time()

    asyncio.create_task(_watch_paper_process(proc))

    logger.info(
        "Paper session started: strategy=%s pid=%d capital=%s leverage=%s",
        body.strategy, proc.pid, body.capital, body.leverage,
    )

    return {"status": "started", "pid": proc.pid, "strategy": body.strategy}


@router.post("/api/nautilus/live/stop")
async def stop_paper_session() -> dict:
    """Write the stop-file to request graceful shutdown of the running paper session.

    The runner's _StopFileWatcherThread detects the file within ~1s and calls
    node.stop(), which unblocks node.run() and triggers the existing finally
    sequence (node.stop -> _save_state -> recorder.flush -> dispose).

    Idempotent: returns {status: "not_running"} with HTTP 200 if no session is active.
    Does NOT hard-kill the process — graceful shutdown is always used.
    """
    if not _session_is_live():
        return {"status": "not_running"}

    try:
        _STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STOP_FILE.write_text("stop", encoding="utf-8")
        logger.info("Stop-file written — paper session graceful shutdown requested.")
    except Exception as exc:
        logger.error("Could not write stop-file: %s", exc)
        raise HTTPException(status_code=500, detail=f"Could not write stop-file: {exc}")

    return {"status": "stop_requested"}


# ── WebSocket endpoint ─────────────────────────────────────────────────────────

@router.websocket("/ws/nautilus/live")
async def ws_live(websocket: WebSocket) -> None:
    """Stream live engine snapshots to the frontend via WebSocket.

    Polls the snapshot file every 500ms; pushes a message only when mtime
    changes (avoids redundant JSON serialization on every tick).

    Message format:
        {"type": "snapshot", "data": {...}}  — motor running
        {"type": "offline"}                  — motor not running / file absent
    """
    await websocket.accept()
    logger.info("WS /ws/nautilus/live: client connected")

    last_mtime: float = -1.0
    last_status: str = ""
    snapshot: dict = _OFFLINE_RESPONSE

    try:
        while True:
            await asyncio.sleep(_POLL_INTERVAL_S)

            mtime = _snapshot_mtime()

            if mtime == 0.0:
                # File absent — motor offline
                if last_status != "offline":
                    last_status = "offline"
                    await websocket.send_json({"type": "offline"})
                last_mtime = -1.0
                continue

            # Re-read only when the file changed (avoids redundant JSON parse),
            # but re-evaluate freshness every poll so a session that dies/stalls
            # while the client is connected transitions to offline within
            # _HEARTBEAT_STALE_S — the file mtime stops advancing in that case.
            file_changed = mtime != last_mtime
            if file_changed:
                last_mtime = mtime
                snapshot = _read_snapshot()

            if not _snapshot_is_fresh(snapshot):
                # Offline status OR stale/orphan snapshot (frozen data on disk).
                if last_status != "offline":
                    last_status = "offline"
                    await websocket.send_json({"type": "offline"})
                continue

            # Fresh running snapshot — push on file change or offline→running flip.
            if file_changed or last_status != "running":
                last_status = "running"
                await websocket.send_json({"type": "snapshot", "data": snapshot})

    except WebSocketDisconnect:
        logger.info("WS /ws/nautilus/live: client disconnected")
    except asyncio.CancelledError:
        logger.debug("WS /ws/nautilus/live: task cancelled")
    except Exception as exc:
        logger.warning("WS /ws/nautilus/live: unexpected error: %s", exc)
    finally:
        try:
            await websocket.close()
        except Exception:
            pass
