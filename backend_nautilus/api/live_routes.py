"""API endpoints for Nautilus live paper trading monitor.

Routes:
- GET  /api/nautilus/live/state
      Returns current live_state_snapshot.json or {"status": "offline"} if the
      motor is not running (file absent or unreadable).

- WS   /ws/nautilus/live
      WebSocket: polls the snapshot file every 500ms, pushes updates when the
      file mtime changes. Handles WebSocketDisconnect and asyncio.CancelledError
      cleanly to avoid zombie coroutines.

Path resolution uses Path(__file__).parent to anchor to the project root
regardless of cwd at uvicorn launch — same pattern as backtest_routes.py.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

router = APIRouter()

# ── Constants ──────────────────────────────────────────────────────────────────

_PROJECT_ROOT = Path(__file__).parent.parent.parent  # RTB-Flow-v1.0/
_SNAPSHOT_FILE = _PROJECT_ROOT / "logs" / "live_state_snapshot.json"
_POLL_INTERVAL_S = 0.5

_OFFLINE_RESPONSE = {"status": "offline"}


# ── Helpers ────────────────────────────────────────────────────────────────────

def _read_snapshot() -> dict:
    """Read and parse the snapshot file. Returns offline sentinel on any error."""
    try:
        if not _SNAPSHOT_FILE.exists():
            return _OFFLINE_RESPONSE
        with open(_SNAPSHOT_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        logger.debug("Could not read live snapshot: %s", exc)
        return _OFFLINE_RESPONSE


def _snapshot_mtime() -> float:
    """Return file mtime or 0 if file absent."""
    try:
        return os.path.getmtime(_SNAPSHOT_FILE)
    except OSError:
        return 0.0


# ── REST endpoint ──────────────────────────────────────────────────────────────

@router.get("/api/nautilus/live/state")
async def get_live_state() -> dict:
    """Return the latest live engine snapshot, or {"status": "offline"}."""
    return _read_snapshot()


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

    try:
        while True:
            await asyncio.sleep(_POLL_INTERVAL_S)

            mtime = _snapshot_mtime()

            if mtime == 0.0:
                # File absent — motor offline
                if last_status != "offline":
                    last_status = "offline"
                    await websocket.send_json({"type": "offline"})
                continue

            if mtime == last_mtime:
                # File unchanged — no need to push
                continue

            last_mtime = mtime
            snapshot = _read_snapshot()
            status = snapshot.get("status", "offline")

            if status == "offline":
                if last_status != "offline":
                    last_status = "offline"
                    await websocket.send_json({"type": "offline"})
            else:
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
