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
      Spawn a paper or testnet-market-data .venv-nautilus subprocess for the
      given strategy. Body: {strategy: str, capital?: float, leverage?: int,
      mode?: "paper"|"testnet"}
      Safety boundary: args built here NEVER contain --testnet-exec or
      --real/--mainnet-exec — those only ever arm real order submission
      (testnet or mainnet exec API) and are CLI-only. `mode="testnet"` appends
      ONLY --testnet (testnet market data, still fills via the Sandbox/
      SimulatedExchange — the SAME execution path as paper).
      Start ALWAYS appends --execution-mode nautilus_trade_fill (native
      Sandbox/SimulatedExchange path, matching LiveConfig default and CLI
      default). This is the explicit declaration/enforcement for paper native
      (nautilus-paper-native-same-path). The flag appears in argv, ps, and logs.

- POST /api/nautilus/live/clear-diagnostic
      Delete a terminal reconciliation_refused diagnostic snapshot from disk
      (optional ?session_id=). Refuses (409) to clear anything that is not
      exactly that diagnostic status; no-ops if the snapshot is absent. Paired
      with the /start 409 guard below so a refusal can be explicitly
      acknowledged instead of silently overwritten.

- POST /api/nautilus/live/stop
      Write the stop-file to request graceful shutdown of a running session.
      Two modes:
      1. Per-session (``session_id`` given, not ``"_legacy"``):
         Writes ``logs/sessions/<session_id>/stop.request``. Any session with
         evidence (directory/snapshot/gaveup/heartbeat) is stoppable — not only
         fresh ones — so hung/wedged/starting nodes can be stopped.
      2. Legacy singleton (``session_id`` absent or ``"_legacy"``):
         Writes ``logs/live_paper_stop.request``.
      The runner's _StopFileWatcherThread detects the file within ~1s and
      triggers node.stop() for graceful shutdown (node.stop → _save_state →
      recorder.flush → dispose).

Path resolution uses Path(__file__).parent to anchor to the project root
regardless of cwd at uvicorn launch — same pattern as backtest_routes.py.

Auth: no auth (local tool) by default. The MUTATING endpoints (/start, /stop,
/flatten) accept an OPT-IN token guard (see `require_live_api_token`) enabled
by setting env `RTB_LIVE_API_TOKEN`. When unset, behavior is unchanged from
the historical tokenless default — this API is expected to run bound to
loopback only regardless of the guard's state (binding is a uvicorn-level
concern, out of scope for this module).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, field_validator

from backend_nautilus.heartbeat_contract import HEARTBEAT_STALE_S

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
_FLATTEN_FILE = _PROJECT_ROOT / "logs" / "live_paper_flatten.request"
_SESSION_LOG = _PROJECT_ROOT / "logs" / "live_paper_session.log"
_STRATEGIES_DIR = _PROJECT_ROOT / "backend" / "signals" / "strategies"
_SESSIONS_DIR = _PROJECT_ROOT / "logs" / "sessions"  # per-session dirs (PR2b)
_POLL_INTERVAL_S = 0.5
# _HEARTBEAT_STALE_S ← re-exported from backend_nautilus.heartbeat_contract (shared constant)
_HEARTBEAT_STALE_S = HEARTBEAT_STALE_S

# ── Start-guard lock — prevents concurrent /start calls from spawning duplicate
# singleton processes.  Per-session start (future) would use a different lock or
# keyed lock; this protects the module-level _paper_process state machine.
_start_lock = asyncio.Lock()

_OFFLINE_RESPONSE = {"status": "offline"}

# ── Opt-in token guard for MUTATING endpoints (/start, /stop, /flatten) ───────
# No auth (local tool) is the historical default for this API — it is expected
# to run bound to loopback only (see uvicorn launch in supervisor.py /
# run scripts; this module never changes the bind host). This guard is
# ADDITIVE and OFF by default: unset RTB_LIVE_API_TOKEN preserves the exact
# tokenless behavior the existing frontend cockpit relies on. Setting the env
# var requires callers to present it via header before any mutating side
# effect (subprocess spawn, stop/flatten file write) runs.
_LIVE_API_TOKEN_ENV = "RTB_LIVE_API_TOKEN"
_LIVE_API_TOKEN_HEADER = "X-RTB-Live-Token"

# One-time (not per-request) warning emitted the first time a mutating call is
# made while the token is unset — avoids log spam on a busy polling frontend.
_unauth_warning_emitted = False

# ── Module-level session state (single-session guard) ─────────────────────────
# These are set by /start and cleared by the watcher task when the process exits.
# After a backend restart, these are None — orphan detection falls back to snapshot.

_paper_process: Optional[subprocess.Popen] = None
_paper_pid: Optional[int] = None
_paper_strategy: Optional[str] = None
_paper_session_id: Optional[str] = None
_paper_started_ts: Optional[float] = None


# ── Pydantic models ────────────────────────────────────────────────────────────

# Allow-list for the `mode` field on POST /start. "real"/"mainnet" are
# INTENTIONALLY excluded — HTTP can never arm mainnet (design "HTTP arming").
_ALLOWED_START_MODES = frozenset({"paper", "testnet"})

# Evaluation/execution metadata propagated from the session snapshot into the
# lightweight session listing so paper sessions can be compared with Replay.
_SESSION_METADATA_KEYS = (
    "evaluation_mode",
    "evaluation_interval_seconds",
    "evaluation_l2_update_ms",
    "entry_order",
    "max_slippage_bps",
    "liquidity_assumption",
    "entries_killed",
    "limit_tif_entry",
    "entries_refused",
    "entries_refused_by_reason",
    "depth_feed",
    "protection_faults",
    "protection_fault_count",
    "protection_fault_last",
)


class StartPaperBody(BaseModel):
    """Request body for POST /api/nautilus/live/start."""

    strategy: str
    capital: Optional[float] = None
    leverage: Optional[int] = None
    # mode: "paper" (default) or "testnet". "real"/"mainnet" are rejected —
    # mainnet arming is CLI-only (--real/--mainnet-exec + --confirm-mainnet).
    # See design "HTTP arming" and mainnet-execution-safety spec.
    mode: str = "paper"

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

    # NOTE: `mode` is deliberately NOT rejected here via a raising
    # @field_validator — a Pydantic ValidationError surfaces as HTTP 422,
    # which is ambiguous with respect to the spec's explicit "400/403 refusal"
    # intent for real/mainnet. Instead, `_start_paper_session_locked` performs
    # an explicit pre-check and raises HTTPException(400, ...) for any mode
    # outside the allow-list — guaranteeing an unambiguous refusal BEFORE any
    # subprocess is spawned.

    @field_validator("capital")
    @classmethod
    def _validate_capital(cls, v: Optional[float]) -> Optional[float]:
        """Reject non-positive or non-finite capital (NaN, inf, ≤0 when provided)."""
        if v is not None:
            if not math.isfinite(v):
                raise ValueError("capital must be a finite number (not NaN or inf)")
            if v <= 0:
                raise ValueError("capital must be positive (> 0)")
        return v

    @field_validator("leverage")
    @classmethod
    def _validate_leverage(cls, v: Optional[int]) -> Optional[int]:
        """Reject leverage outside Binance USDT-M futures range (1-125)."""
        if v is not None and not (1 <= v <= 125):
            raise ValueError("leverage must be between 1 and 125")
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


def _read_snapshot_dict(path: Path) -> Optional[dict]:
    """Read a snapshot file, returning None when absent/unreadable.

    Unlike ``_read_snapshot`` this preserves the difference between a real
    snapshot and an unreadable one, so missing data is reported as missing
    instead of as a clean/flat state.
    """
    try:
        if not path.exists():
            return None
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception as exc:
        logger.debug("Could not read snapshot at %s: %s", path, exc)
        return None


def _int_or_none(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _float_or_none(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _bool_or_none(value) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _snapshot_has_open_exposure(snapshot: dict) -> bool:
    """True when the last snapshot shows a position or live orders."""
    position = snapshot.get("position")
    if isinstance(position, dict):
        if position:
            return True
    elif position not in (None, False, 0):
        return True
    for key in ("open_orders", "live_orders", "open_algo_orders"):
        value = snapshot.get(key)
        if isinstance(value, list) and value:
            return True
    return False


def _flatten_failure_or_none(snapshot: dict) -> Optional[bool]:
    keys = (
        "flatten_last_result",
        "flatten_last_error",
        "flatten_execution_failure_count",
        "flatten_retry_count",
    )
    if not any(key in snapshot for key in keys):
        return None
    last_result = snapshot.get("flatten_last_result")
    if isinstance(last_result, str) and last_result.strip().lower() in (
        "error", "unconfirmed", "schedule_failed", "failed",
    ):
        return True
    if snapshot.get("flatten_last_error"):
        return True
    for key in ("flatten_execution_failure_count", "flatten_retry_count"):
        count = _int_or_none(snapshot.get(key))
        if count is not None and count > 0:
            return True
    return False


def _flatten_symbol(snapshot: dict) -> str:
    raw = str(snapshot.get("symbol") or "BTCUSDT").strip().upper()
    for suffix in ("-PERP", "_PERP", ".BINANCE", "-BINANCE"):
        if raw.endswith(suffix):
            raw = raw[: -len(suffix)]
    if "-" in raw:
        raw = raw.split("-", 1)[0]
    if "." in raw:
        raw = raw.split(".", 1)[0]
    return raw or "BTCUSDT"


def _flatten_command(snapshot: dict, *, fresh: bool) -> str | None:
    venue = snapshot.get("execution_venue")
    if venue not in ("binance_testnet", "binance_mainnet"):
        return None
    venv = (
        ".venv-nautilus/Scripts/python.exe" if os.name == "nt"
        else ".venv-nautilus/bin/python"
    )
    symbol = _flatten_symbol(snapshot)
    parts = [venv, "scripts/flatten_venue.py"]
    if venue == "binance_mainnet":
        parts += ["--mainnet", "--flatten", "--confirm", f"FLATTEN-MAINNET-{symbol}"]
    else:
        parts += ["--flatten", "--confirm", f"FLATTEN-{symbol}"]
    if fresh and str(snapshot.get("status") or "").lower() != "offline":
        parts.append("--confirm-live-process")
    return " ".join(parts)


def _session_safety_fields(snapshot: Optional[dict], *, fresh: bool) -> dict:
    """Extract the operator safety fields from one snapshot.

    Missing data stays ``None`` (never coerced to 0/False/"fine").
    """
    if not isinstance(snapshot, dict):
        return {
            "possible_open_position": None,
            "died_with_position": False,
            "unconfirmed_flat": False,
            "flatten_command": None,
            "protection_fault_count": None,
            "safety_net_count": None,
            "data_delay_entry_hold": None,
            "unproved_in_a_row": None,
            "kill_switch_tripped": None,
            "flatten_failure": None,
            "daily_loss_used_usdt": None,
            "daily_loss_limit_usdt": None,
        }
    possible = _snapshot_has_open_exposure(snapshot)
    snapshot_status = snapshot.get("status")
    died = bool(
        possible
        and not fresh
        and snapshot_status not in ("offline", "reconciliation_refused")
    )
    incomplete_reason = snapshot.get("result_incomplete_reason")
    incomplete = isinstance(incomplete_reason, str) and bool(incomplete_reason.strip())
    unconfirmed_flat = bool(
        snapshot_status == "offline" and (possible or incomplete)
    )
    protection_fault_count = _int_or_none(snapshot.get("protection_fault_count"))
    if protection_fault_count is None and isinstance(snapshot.get("protection_faults"), dict):
        protection_fault_count = _int_or_none(snapshot["protection_faults"].get("count"))
    safety_net_count = _int_or_none(snapshot.get("safety_net_count"))
    if safety_net_count is None and isinstance(snapshot.get("safety_net"), dict):
        safety_net_count = _int_or_none(snapshot["safety_net"].get("count"))
    data_delay = snapshot.get("data_delay")
    data_delay_entry_hold = (
        _bool_or_none(data_delay.get("entry_hold"))
        if isinstance(data_delay, dict) else None
    )
    mass_status = snapshot.get("mass_status_reconciliation")
    unproved_in_a_row = (
        _int_or_none(mass_status.get("unproved_in_a_row"))
        if isinstance(mass_status, dict) else None
    )
    gate = snapshot.get("gate_status")
    kill_switch_tripped = (
        _bool_or_none(gate.get("kill_switch_tripped"))
        if isinstance(gate, dict) else None
    )
    daily_loss_limit_usdt = (
        _float_or_none(gate.get("max_daily_loss_usdt"))
        if isinstance(gate, dict) else None
    )
    daily_loss_used_usdt = None
    if isinstance(gate, dict):
        for key in ("daily_loss_used_usdt", "daily_loss_used"):
            if key in gate:
                daily_loss_used_usdt = _float_or_none(gate.get(key))
                break
    if daily_loss_used_usdt is None:
        for key in ("daily_loss_used_usdt", "daily_loss_used"):
            if key in snapshot:
                daily_loss_used_usdt = _float_or_none(snapshot.get(key))
                break
    return {
        "possible_open_position": possible,
        "died_with_position": died,
        "unconfirmed_flat": unconfirmed_flat,
        "flatten_command": (
            _flatten_command(snapshot, fresh=fresh)
            if possible else None
        ),
        "protection_fault_count": protection_fault_count,
        "safety_net_count": safety_net_count,
        "data_delay_entry_hold": data_delay_entry_hold,
        "unproved_in_a_row": unproved_in_a_row,
        "kill_switch_tripped": kill_switch_tripped,
        "flatten_failure": _flatten_failure_or_none(snapshot),
        "daily_loss_used_usdt": daily_loss_used_usdt,
        "daily_loss_limit_usdt": daily_loss_limit_usdt,
    }


def _snapshot_mtime() -> float:
    """Return legacy singleton snapshot mtime (backward-compat for WS endpoint)."""
    return _get_mtime(_SNAPSHOT_FILE)


# Status values that represent an actively-publishing session (publisher is
# writing heartbeats).  "exit_wedged" means the exit path is jammed but the
# node is still alive — heartbeat is fresh, indicators update, snapshot is
# current.  Treating it as "offline" hides the wedge from the operator.
_ALIVE_STATUSES = frozenset({"running", "exit_wedged"})


def _snapshot_is_fresh(snapshot: dict, path: Optional[Path] = None) -> bool:
    """Return True only if the snapshot is a LIVE session with a recent heartbeat.

    A snapshot file persists on disk after a session dies (crash, kill, or a
    shutdown that did not flip status to "offline"). Without a freshness check
    the consumer paths (WS, /state) would serve that orphan file as if it were
    live — showing frozen data behind a green LIVE badge. We treat a snapshot as
    live only when:
      - status is one of ``_ALIVE_STATUSES`` (``"running"``, ``"exit_wedged"``), AND
      - the heartbeat is recent (publisher writes every ~0.5s; > _HEARTBEAT_STALE_S
        without an update means the session is dead/stalled).

    ``"exit_wedged"`` is a degraded-but-alive state: the publisher still writes
    heartbeats, indicators keep updating, and the snapshot is current — but
    native exit orders are failing.  The operator must be alerted, not shown
    "offline" (which would hide the wedge).

    Heartbeat source preference: explicit ``heartbeat_ts`` field (sim/wall ms);
    falls back to the file mtime when the field is absent.

    Args:
        snapshot: Parsed snapshot dict.
        path: Snapshot file path used for the mtime fallback. Defaults to the
              legacy singleton ``_SNAPSHOT_FILE`` when None.
    """
    if snapshot.get("status") not in _ALIVE_STATUSES:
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
            raw_snapshot = _read_snapshot_dict(snap_path) if snap_path.exists() else None
            snapshot = raw_snapshot if raw_snapshot is not None else _OFFLINE_RESPONSE
            gaveup = _read_snapshot(gaveup_path) if gaveup_path.exists() else {}
            fresh = _snapshot_is_fresh(snapshot, snap_path)
            # A fresh running snapshot from a new spawn wins over an old halt marker.
            halted = gaveup_path.exists() and not fresh
            safety = _session_safety_fields(raw_snapshot, fresh=fresh)

            if raw_snapshot is not None and snapshot.get("status") == "reconciliation_refused":
                # NEW-4 (cockpit follow-up): a mainnet arm-refusal diagnostic is
                # never "fresh" (it is not in _ALIVE_STATUSES by design — the
                # node never calls node.run()), so without this branch it fell
                # through to "offline", hiding the refusal from the session
                # list. Surface it as its own status so the operator sees the
                # refused session and can act on it (see
                # POST /api/nautilus/live/clear-diagnostic).
                status = "refused"
            elif halted:
                status = "halted"
            elif fresh:
                # Preserve the publisher's declared status so "exit_wedged" is
                # surfaced to the operator instead of being masked as "running".
                declared = snapshot.get("status")
                status = declared if declared in _ALIVE_STATUSES else "running"
            elif safety["unconfirmed_flat"]:
                status = "unconfirmed_flat"
            elif safety["died_with_position"]:
                # Process died / heartbeat stopped with a position or live
                # orders in its last snapshot — distinct from a clean stop.
                status = "dead_with_position"
            else:
                status = "offline"

            entry = {
                "session_id": str(gaveup.get("session_id") or session_id),
                "strategy": snapshot.get("strategy") or gaveup.get("strategy") or session_id,
                "status": status,
                "heartbeat_ts": snapshot.get("heartbeat_ts"),
                "fresh": fresh and not halted,
                "capital": snapshot.get("capital"),
                "pnl_pct": snapshot.get("pnl_pct"),
                "position": snapshot.get("position"),
                **safety,
            }
            for _meta_key in _SESSION_METADATA_KEYS:
                if _meta_key in snapshot:
                    entry[_meta_key] = snapshot[_meta_key]
            sessions.append(entry)

    # 2. Legacy singleton (logs/live_state_snapshot.json) → id="_legacy"
    if _SNAPSHOT_FILE.exists():
        raw_snapshot = _read_snapshot_dict(_SNAPSHOT_FILE)
        snapshot = raw_snapshot if raw_snapshot is not None else _OFFLINE_RESPONSE
        fresh = _snapshot_is_fresh(snapshot)
        safety = _session_safety_fields(raw_snapshot, fresh=fresh)
        # NEW-4 (cockpit follow-up): surface a mainnet arm-refusal diagnostic
        # as its own status instead of letting it fall through to "offline"
        # (see the matching branch in the per-session loop above for why).
        if raw_snapshot is not None and snapshot.get("status") == "reconciliation_refused":
            status = "refused"
        elif fresh:
            # Preserve the publisher's declared status so "exit_wedged" is
            # surfaced to the operator instead of being masked as "running".
            declared = snapshot.get("status")
            status = declared if declared in _ALIVE_STATUSES else "running"
        elif safety["unconfirmed_flat"]:
            status = "unconfirmed_flat"
        elif safety["died_with_position"]:
            status = "dead_with_position"
        else:
            status = "offline"
        entry = {
            "session_id": "_legacy",
            "strategy": snapshot.get("strategy", "legacy"),
            "status": status,
            "heartbeat_ts": snapshot.get("heartbeat_ts"),
            "fresh": fresh,
            "capital": snapshot.get("capital"),
            "pnl_pct": snapshot.get("pnl_pct"),
            "position": snapshot.get("position"),
            **safety,
        }
        for _meta_key in _SESSION_METADATA_KEYS:
            if _meta_key in snapshot:
                entry[_meta_key] = snapshot[_meta_key]
        sessions.append(entry)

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
    # _snapshot_is_fresh now accepts "running" and "exit_wedged" as alive statuses.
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

    SAFETY: The watcher only clears globals if the watched process (``proc``)
    still matches the current ``_paper_process``.  If a NEW /start was issued
    while this watcher was still awaiting the old process, the globals now
    belong to the new process and this stale watcher MUST NOT touch them.
    Likewise, the stop-file is only unlinked when the watched process is still
    the current one — otherwise the new session's stop-file could be deleted
    by the old watcher's finally block.
    """
    global _paper_process, _paper_pid, _paper_strategy, _paper_session_id, _paper_started_ts
    try:
        await asyncio.to_thread(proc.wait)
    except Exception as exc:
        logger.debug("Paper process watcher error: %s", exc)
    finally:
        if _paper_process is proc:
            _paper_process = None
            _paper_pid = None
            _paper_strategy = None
            _paper_session_id = None
            _paper_started_ts = None
            try:
                if _STOP_FILE.exists():
                    _STOP_FILE.unlink()
            except Exception:
                pass
            logger.info("Paper session ended — module state cleared.")
        else:
            logger.debug(
                "Paper process watcher: proc %s is no longer the current process "
                "(current pid=%s); skipping state clear.",
                proc.pid,
                _paper_pid,
            )


def require_live_api_token(
    x_rtb_live_token: Optional[str] = Header(None, alias=_LIVE_API_TOKEN_HEADER),
    authorization: Optional[str] = Header(None),
) -> None:
    """FastAPI dependency guarding the MUTATING live endpoints (/start, /stop, /flatten).

    Opt-in via env `RTB_LIVE_API_TOKEN` — backward-compatible by default:

    - Unset/empty (default): no-op, current tokenless behavior is preserved
      exactly (the existing frontend cockpit keeps working unmodified). Emits
      a ONE-TIME `logger.warning` on the first mutating call reminding the
      operator that these endpoints are unauthenticated and the API must stay
      bound to loopback only.
    - Set: the caller MUST present the token via header `X-RTB-Live-Token:
      <token>` or `Authorization: Bearer <token>`. Missing/mismatched token
      raises HTTPException(401) BEFORE any side effect (no subprocess spawn,
      no stop/flatten file write) — this dependency runs before the route body.

    Uses `hmac.compare_digest` for constant-time comparison and never logs the
    token value itself.
    """
    global _unauth_warning_emitted

    expected = os.environ.get(_LIVE_API_TOKEN_ENV, "")
    if not expected:
        if not _unauth_warning_emitted:
            _unauth_warning_emitted = True
            logger.warning(
                "Mutating live endpoints (/start, /stop, /flatten) are running "
                "UNAUTHENTICATED (%s is unset). This API must stay bound to "
                "loopback only. Set %s to require a token on these endpoints.",
                _LIVE_API_TOKEN_ENV, _LIVE_API_TOKEN_ENV,
            )
        return

    presented = x_rtb_live_token
    if not presented and authorization:
        if authorization.lower().startswith("bearer "):
            presented = authorization[len("bearer "):].strip()

    if not presented or not hmac.compare_digest(presented, expected):
        raise HTTPException(status_code=401, detail="missing or invalid live API token")


def require_mainnet_token(
    session_id: Optional[str] = None,
    x_rtb_live_token: Optional[str] = Header(None, alias=_LIVE_API_TOKEN_HEADER),
    authorization: Optional[str] = Header(None),
) -> None:
    """FastAPI dependency guarding mutating live endpoints against an
    unauthenticated caller flattening/stopping a REAL-MONEY mainnet session
    (F3, forensic audit fix).

    Root cause this closes: `require_live_api_token` is a NO-OP when
    `RTB_LIVE_API_TOKEN` is unset (the historical opt-in default, preserved
    above for paper/testnet usability), and the project's own default
    `BACKEND_HOST=0.0.0.0` contradicts the "loopback-only" assumption that
    opt-in auth relies on. Without this guard, an unauthenticated LAN caller
    could force-close or kill a running mainnet session.

    Classification is FRESHNESS-INDEPENDENT (round-2 forensic fix, both
    blind judges): the mode is resolved via `_resolve_snapshot_path` +
    `_read_snapshot` — the RAW persisted snapshot — never
    `_resolve_snapshot_for_session`, which applies the heartbeat freshness
    gate (`_snapshot_is_fresh`) and collapses a stale-but-mainnet snapshot
    to `_OFFLINE_RESPONSE` (no `mode` key). WHICH LANE a session belongs to
    does not change when its heartbeat goes stale, and the publisher thread
    swallows all exceptions — a persistent `_build_snapshot`/
    `_atomic_write_json` failure can leave the node TRADING mainnet while
    the snapshot goes stale/unreadable on disk. Gating classification on
    freshness would silently reopen the hole this guard exists to close.

    Decision rule (fail-closed):
      - raw `mode == "mainnet"` -> a valid `RTB_LIVE_API_TOKEN` match is
        MANDATORY (unset expected OR unset presented OR mismatch -> 403),
        regardless of heartbeat staleness.
      - raw `mode` is a definite non-mainnet value (`"paper"`/`"testnet"`)
        -> no-op (defer to the opt-in `require_live_api_token` above).
      - the snapshot PATH exists on disk but the raw read did not yield a
        usable `mode` (corrupt/unreadable JSON, or a `mode`-less dict) ->
        FAIL CLOSED: an existing session that cannot be proven non-mainnet
        must not be mutated unauthenticated, so the token is required too.
      - no snapshot path/session at all (nothing to mutate, or an invalid
        `session_id` that will be rejected elsewhere) -> no-op.

    NEVER logs the token value.
    """
    snap_path = _resolve_snapshot_path(session_id)
    if snap_path is None:
        # Invalid/unresolvable session_id — nothing to mutate under this
        # identifier; the route itself will reject it independently.
        return

    raw = _read_snapshot(snap_path)
    mode = raw.get("mode") if isinstance(raw, dict) else None

    if mode in ("paper", "testnet"):
        return
    if mode != "mainnet":
        # mode missing/unclassifiable (corrupt file, offline sentinel, or a
        # mode-less dict). Only fail closed if there is something on disk to
        # protect — an absent snapshot means no session exists yet.
        if not snap_path.exists():
            return
        # Existing-but-unclassifiable session: treat as potentially mainnet.

    expected = os.environ.get(_LIVE_API_TOKEN_ENV, "")
    presented = x_rtb_live_token
    if not presented and authorization:
        if authorization.lower().startswith("bearer "):
            presented = authorization[len("bearer "):].strip()

    if not expected or not presented or not hmac.compare_digest(presented, expected):
        raise HTTPException(
            status_code=403,
            detail="mainnet sessions require RTB_LIVE_API_TOKEN for mutating operations",
        )


# ── REST endpoints ─────────────────────────────────────────────────────────────

@router.get("/api/nautilus/live/state")
async def get_live_state() -> dict:
    """Return the latest live engine snapshot, or {"status": "offline"}.

    A stale/orphan snapshot (status "running" or "exit_wedged" but heartbeat too
    old) is reported as offline so the UI never shows frozen data behind a live
    badge.  A fresh "exit_wedged" snapshot is returned as-is — the consumer
    should alert on the status field.
    """
    snapshot = _read_snapshot()
    if snapshot.get("status") in _ALIVE_STATUSES and not _snapshot_is_fresh(snapshot):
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
        if snapshot.get("status") in _ALIVE_STATUSES and not _snapshot_is_fresh(snapshot):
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
    if snapshot.get("status") in _ALIVE_STATUSES and not _snapshot_is_fresh(snapshot, snap_path):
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


@router.post("/api/nautilus/live/start", dependencies=[Depends(require_live_api_token)])
async def start_paper_session(body: StartPaperBody) -> dict:
    """Spawn a paper or testnet .venv-nautilus subprocess for the given strategy.

    SAFETY BOUNDARY: the cmd array built here NEVER contains --testnet-exec or
    --real/--mainnet-exec, under ANY body field combination — those are the
    ONLY flags that arm real order submission (testnet or mainnet exec API),
    and both are CLI-only. `mode="testnet"` appends ONLY --testnet (testnet
    market data, Sandbox/SimulatedExchange fills — same execution path as
    paper). Mainnet arming is CLI-only — this endpoint physically cannot
    reach it.

    Sequence:
      1. Acquire start lock (prevents concurrent /start from spawning duplicates).
      2. Validate NAUTILUS_VENV_PATH (HTTP 400 before any spawn if missing).
      3. Single-session guard (HTTP 409 if already live).
      4. Delete stale stop-file — only AFTER the 409 guard, so a /stop racing a
         /start cannot have its stop-file wiped while a session keeps running.
      5. Build args (paper-only, no testnet flags).
      6. Popen with dedicated log file.
      7. Store session state; launch watcher task.

    Returns: {status: "started", pid: int, strategy: str}
    """
    global _paper_process, _paper_pid, _paper_strategy, _paper_session_id, _paper_started_ts

    # 1. Acquire async lock — serialises concurrent /start calls to prevent
    #    interleaved _session_is_live() checks from BOTH seeing "no session"
    #    and spawning duplicate processes (start-race).
    async with _start_lock:
        return await _start_paper_session_locked(body)


async def _start_paper_session_locked(body: StartPaperBody) -> dict:
    """Core start logic — called under _start_lock to serialise concurrent /start calls.

    SAFETY BOUNDARY: the cmd array built here NEVER contains --testnet-exec or
    --real/--mainnet-exec under ANY body field combination — those are the
    ONLY flags that arm real order submission (testnet or mainnet exec API).
    This is the ONLY place args are constructed for the runner. No branch in
    this function may add either flag; `mode="testnet"` is the only case that
    appends a flag beyond the paper defaults, and it appends --testnet only
    (testnet market data, still Sandbox/SimulatedExchange fills).

    Sequence (under lock):
      0. Validate `body.mode` against the paper/testnet allow-list (HTTP 400
         before any spawn — mainnet/real is CLI-only, never HTTP-armable).
      1. Validate NAUTILUS_VENV_PATH (HTTP 400 before any spawn if missing).
      2. Single-session guard (HTTP 409 if already live).
      3. Delete stale stop-file — only AFTER the 409 guard, so a /stop racing a
         /start cannot have its stop-file wiped while a session keeps running.
      4. Build args (mode-dependent: paper appends nothing extra, testnet
         appends --testnet only; mainnet/real can never reach this point).
      5. Capture stop-cleanup cutoff timestamp — AFTER stale cleanup, BEFORE Popen.
         Passed to child via RTB_STOP_CLEANUP_CUTOFF_TS so a /stop issued immediately
         after /start returns is not deleted as stale during child boot cleanup.
      6. Popen with dedicated log file.
      7. Store session state; launch watcher task.

    Returns: {status: "started", pid: int, strategy: str, mode: str}
    """
    global _paper_process, _paper_pid, _paper_strategy, _paper_session_id, _paper_started_ts

    # 0. Mode allow-list — explicit pre-check guarantees an unambiguous HTTP 400
    #    (not a 422 Pydantic validation error) for any mode outside {paper, testnet}.
    #    This is the one and only place `mode` is interpreted into runner flags.
    if body.mode not in _ALLOWED_START_MODES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"mode must be one of {sorted(_ALLOWED_START_MODES)}. "
                "Mainnet/real execution cannot be armed via HTTP — use the CLI "
                "(scripts/run_live_nautilus.py --real --confirm-mainnet <token>)."
            ),
        )

    # 1. Validate venv (HTTP 400 raised here if not configured — no Popen yet)
    venv_python = _get_paper_venv_python()

    # 1b. Refuse to start over an un-acknowledged mainnet arm-refusal
    #     diagnostic (NEW-7/NEW-8 cockpit follow-up). A `reconciliation_refused`
    #     snapshot is a terminal diagnostic left on disk by
    #     scripts/run_live_nautilus.py when a mainnet arm attempt is
    #     fail-closed refused (persisted/ambiguous position found at restart).
    #     The API /start path always targets the legacy singleton snapshot
    #     (StartPaperBody carries no session_id — API-launched sessions never
    #     set _paper_session_id), so the singleton is the only target to check
    #     here. Without this guard, a direct API call (or a second browser
    #     tab — the frontend already disables Start in this state) could
    #     silently overwrite the refusal record with a fresh session's
    #     snapshot before the operator ever saw it. Cleared explicitly via
    #     POST /api/nautilus/live/clear-diagnostic.
    if _read_snapshot().get("status") == "reconciliation_refused":
        raise HTTPException(
            status_code=409,
            detail=(
                "reconciliation diagnostic present — clear it first via "
                "POST /api/nautilus/live/clear-diagnostic"
            ),
        )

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
    # SAFETY BOUNDARY: --real/--mainnet-exec is NEVER appended here, under ANY
    # body field combination. This is the one and only place the runner
    # command is constructed. `mode="testnet"` appends ONLY --testnet
    # (testnet market data + Sandbox/SimulatedExchange fills — the SAME paper
    # execution path, just pointed at testnet market data); it MUST NEVER
    # append --testnet-exec, which arms REAL order submission against
    # Binance's testnet exec API (JD round-1 fix F8 — HTTP can never arm any
    # real order submission, testnet or mainnet, only the CLI can via
    # --testnet-exec/--real explicitly). `mode="paper"` (default) appends
    # neither. Paper ALWAYS forces --execution-mode nautilus_trade_fill
    # (native Sandbox path) per nautilus-paper-native-same-path SDD. This
    # makes the flag visible in ps, session.log, and operator view; matches
    # LiveConfig default + CLI.
    cmd = [
        venv_python,
        str(_PROJECT_ROOT / "scripts" / "run_live_nautilus.py"),
        "--strategy", body.strategy,
    ]
    if body.capital is not None:
        cmd += ["--capital", str(body.capital)]
    if body.leverage is not None:
        cmd += ["--leverage", str(body.leverage)]
    if body.mode == "testnet":
        cmd += ["--testnet", "--execution-mode", "nautilus_trade_fill"]
    else:
        cmd += ["--execution-mode", "nautilus_trade_fill"]

    # 5. Capture stop-cleanup cutoff timestamp BEFORE spawn.
    # This timestamp is passed to the child so it can distinguish a legitimate
    # stop-file (created by a /stop call after /start returns) from a stale
    # orphan left by a prior crashed process.  Any stop-file with mtime >= this
    # cutoff survives child boot cleanup.  Captured AFTER stale-stop cleanup
    # (step 3) so a leftover file from a prior crash is already gone.
    _stop_cleanup_cutoff_ts = time.time()

    # 6. Open dedicated session log and spawn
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
            env={
                **os.environ,
                "RTB_STOP_CLEANUP_CUTOFF_TS": str(_stop_cleanup_cutoff_ts),
            },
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

    # 7. Store session state and launch background watcher task
    _paper_process = proc
    _paper_pid = proc.pid
    _paper_strategy = body.strategy
    _paper_session_id = None  # API /start uses legacy singleton path (no --session-id)
    _paper_started_ts = time.time()

    asyncio.create_task(_watch_paper_process(proc))

    logger.info(
        "Paper session started: strategy=%s pid=%d capital=%s leverage=%s mode=%s",
        body.strategy, proc.pid, body.capital, body.leverage, body.mode,
    )

    return {"status": "started", "pid": proc.pid, "strategy": body.strategy, "mode": body.mode}


@router.post(
    "/api/nautilus/live/stop",
    dependencies=[Depends(require_live_api_token), Depends(require_mainnet_token)],
)
async def stop_paper_session(session_id: Optional[str] = None) -> dict:
    """Write the stop-file to request graceful shutdown of a running session.

    Two modes:
    1. **Per-session** (``session_id`` given, not ``"_legacy"``):
       Writes ``logs/sessions/<session_id>/stop.request``.
       The runner's _StopFileWatcherThread polls this file every ~1s and
       triggers node.stop() when it appears.  Only the session matching
       ``session_id`` is affected; sibling sessions are untouched.
    2. **Legacy singleton** (``session_id`` absent or ``"_legacy"``):
       Writes ``logs/live_paper_stop.request``.
       Backward-compatible with the single-node /start path.  Only the
       legacy singleton runner watches this file.

    The runner's _StopFileWatcherThread detects the file within ~1s and calls
    node.stop(), which unblocks node.run() and triggers the existing finally
    sequence (node.stop -> _save_state -> recorder.flush -> dispose).

    Idempotent: returns {status: "not_running"} with HTTP 200 if no matching
    session is active.  Does NOT hard-kill the process — graceful shutdown is
    always used.
    """
    # Determine target stop-file based on session_id.
    if session_id is not None and session_id != "_legacy":
        # Validate session_id against the same bare-name contract as /start and
        # /sessions/{session_id}/state.  Rejects traversal, spaces, and control chars.
        if not _STRATEGY_NAME_RE.match(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id")

        stop_path = _SESSIONS_DIR / session_id / "stop.request"

        # Defense-in-depth: ensure the resolved path stays inside sessions root.
        if not stop_path.resolve().is_relative_to(_SESSIONS_DIR.resolve()):
            raise HTTPException(status_code=400, detail="invalid session_id")

        # Per-session stop: write stop.request when ANY reasonable evidence
        # exists for this session (directory, snapshot, gaveup, heartbeat, or
        # process metadata).  A starting/stale/hung node must be stoppable —
        # restricting to only "fresh" sessions would leave wedged nodes
        # unstoppable.  The stop-file is idempotent; if the session has already
        # exited the file is a harmless no-op.
        #
        # P1-1: during startup the publisher may not have created the session
        # directory yet (first snapshot write creates it).  A per-session
        # session_id that passes validation is always stoppable — the stop-file
        # is harmless for non-existent sessions.  Only known-current session
        # metadata or an existing session marker (directory, gaveup, snapshot)
        # gates the write, preventing spurious dir creation for bogus ids.
        session_dir = _SESSIONS_DIR / session_id
        _already_exists = session_dir.exists()
        _matches_current = (
            _paper_session_id is not None
            and _paper_pid is not None
            and session_id == _paper_session_id
        )
        if not _already_exists and not _matches_current:
            return {"status": "not_running", "session_id": session_id}
    else:
        # Legacy singleton mode — backward-compatible.
        stop_path = _STOP_FILE
        if not _session_is_live():
            return {"status": "not_running"}

    try:
        stop_path.parent.mkdir(parents=True, exist_ok=True)
        stop_path.write_text("stop", encoding="utf-8")
        logger.info(
            "Stop-file written — %s graceful shutdown requested.",
            stop_path,
        )
    except Exception as exc:
        logger.error("Could not write stop-file: %s", exc)
        raise HTTPException(status_code=500, detail=f"Could not write stop-file: {exc}")

    result = {"status": "stop_requested"}
    if session_id is not None:
        result["session_id"] = session_id
    return result


def _resolve_snapshot_path(session_id: Optional[str]) -> Optional[Path]:
    """Resolve the raw snapshot file path for `session_id` (or the legacy singleton).

    Mirrors the session_id validation/resolution used by
    GET /sessions/{session_id}/state and POST /flatten|/stop — same regex
    guard and same defense-in-depth containment check against `_SESSIONS_DIR`.
    Unlike `_resolve_snapshot_for_session`, this returns the PATH (not the
    freshness-gated snapshot dict) so callers that need to read-then-delete
    the raw file (e.g. `clear_diagnostic`) never race against, or get masked
    by, the freshness gate — a `reconciliation_refused` diagnostic is never
    "fresh" by design, so gating on freshness here would always look absent.

    Returns None when session_id fails the bare-name/containment validation —
    callers should treat that as an invalid-session-id error.
    """
    if session_id is None or session_id == "_legacy":
        return _SNAPSHOT_FILE
    if not _STRATEGY_NAME_RE.match(session_id):
        return None
    snap_path = _SESSIONS_DIR / session_id / "snapshot.json"
    if not snap_path.resolve().is_relative_to(_SESSIONS_DIR.resolve()):
        return None
    return snap_path


def _resolve_snapshot_for_session(session_id: Optional[str]) -> dict:
    """Return the snapshot dict for `session_id` (or the legacy singleton).

    Mirrors the session_id validation/resolution used by
    GET /sessions/{session_id}/state, INCLUDING the same freshness gate
    (`_snapshot_is_fresh`) that endpoint applies (JD round-1 fix F7) — a
    crashed/stalled session must never be reported as alive just because its
    last snapshot file still has a "running"/"exit_wedged" status on disk.
    Returns the offline sentinel on any validation failure, absent snapshot,
    or stale snapshot — callers treat that as "unavailable".
    """
    if session_id is None or session_id == "_legacy":
        snapshot = _read_snapshot()
        path = None
    else:
        if not _STRATEGY_NAME_RE.match(session_id):
            return _OFFLINE_RESPONSE
        snap_path = _SESSIONS_DIR / session_id / "snapshot.json"
        if not snap_path.resolve().is_relative_to(_SESSIONS_DIR.resolve()):
            return _OFFLINE_RESPONSE
        snapshot = _read_snapshot(snap_path)
        path = snap_path

    if snapshot.get("status") in _ALIVE_STATUSES and not _snapshot_is_fresh(snapshot, path):
        return _OFFLINE_RESPONSE
    return snapshot


@router.post(
    "/api/nautilus/live/flatten",
    dependencies=[Depends(require_live_api_token), Depends(require_mainnet_token)],
)
async def flatten_all_session(session_id: Optional[str] = None) -> dict:
    """Signal the running session (any mode) to flatten all open positions NOW.

    Independent of and faster than the graceful stop-file path (/stop): this
    writes a dedicated flatten-request file that the runner polls, requesting
    an immediate close-all without waiting for a full graceful shutdown
    sequence. Deliberately bypasses any ExecutionGate kill-switch latch check
    at the API layer — a tripped gate (enabled=False) must never block the
    operator's panic button from reaching the process; `ExecutionGate.allow_exit`
    already allows exits after a kill-switch trip (see execution_gate.py).

    Idempotent: returns {status: "not_running"} (HTTP 200) if no matching
    session is active — mirrors /stop's idempotency contract.
    """
    if session_id is not None and session_id != "_legacy":
        if not _STRATEGY_NAME_RE.match(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id")

        flatten_path = _SESSIONS_DIR / session_id / "flatten.request"
        if not flatten_path.resolve().is_relative_to(_SESSIONS_DIR.resolve()):
            raise HTTPException(status_code=400, detail="invalid session_id")

        session_dir = _SESSIONS_DIR / session_id
        _already_exists = session_dir.exists()
        _matches_current = (
            _paper_session_id is not None
            and _paper_pid is not None
            and session_id == _paper_session_id
        )
        if not _already_exists and not _matches_current:
            return {"status": "not_running", "session_id": session_id}
    else:
        flatten_path = _FLATTEN_FILE
        if not _session_is_live():
            return {"status": "not_running"}

    try:
        flatten_path.parent.mkdir(parents=True, exist_ok=True)
        flatten_path.write_text("flatten", encoding="utf-8")
        logger.warning(
            "Flatten-all requested — %s (bypasses ExecutionGate kill-switch by design).",
            flatten_path,
        )
    except Exception as exc:
        logger.error("Could not write flatten-file: %s", exc)
        raise HTTPException(status_code=500, detail=f"Could not write flatten-file: {exc}")

    result = {"status": "flatten_requested"}
    if session_id is not None:
        result["session_id"] = session_id
    return result


@router.post(
    "/api/nautilus/live/clear-diagnostic",
    dependencies=[Depends(require_live_api_token)],
)
async def clear_diagnostic(session_id: Optional[str] = None) -> dict:
    """Delete a terminal `reconciliation_refused` diagnostic snapshot from disk.

    NEW-7/NEW-8 (cockpit follow-up): paired with the /start 409 guard above.
    Because a mainnet arm-refusal diagnostic blocks a fresh /start until it is
    cleared, this endpoint gives the operator an explicit way to acknowledge
    and clear it — otherwise the operator would be stranded unable to start a
    new session after a refusal.

    Safety: ONLY ever deletes a snapshot whose `status` is exactly
    "reconciliation_refused" (a terminal diagnostic written once by
    scripts/run_live_nautilus.py's mainnet arm-refusal path, which never calls
    node.run() afterwards — so the file is guaranteed inert, never a live
    session's snapshot). Resolves the target path via `_resolve_snapshot_path`,
    the SAME session_id validation/containment guard used by /state, /stop,
    and /flatten — never traverses outside the sessions directory.

    Returns:
        {"status": "cleared"}  — the diagnostic snapshot was deleted.
        {"status": "noop"}     — no snapshot file exists at that path (nothing
                                  to clear; also returned if the delete raced
                                  and the file was already gone).
        HTTPException(409)     — a snapshot exists but is NOT a
                                  reconciliation_refused diagnostic (e.g. a
                                  live/normal snapshot, or a file that failed
                                  to parse as JSON) — refuses to delete it.
        HTTPException(400)     — invalid session_id.
    """
    snap_path = _resolve_snapshot_path(session_id)
    if snap_path is None:
        raise HTTPException(status_code=400, detail="invalid session_id")

    if not snap_path.exists():
        return {"status": "noop"}

    snapshot = _read_snapshot(snap_path)
    if snapshot.get("status") != "reconciliation_refused":
        raise HTTPException(
            status_code=409,
            detail="refusing to clear a non-diagnostic snapshot",
        )

    try:
        snap_path.unlink()
    except FileNotFoundError:
        return {"status": "noop"}
    except Exception as exc:
        logger.error("Could not clear diagnostic snapshot %s: %s", snap_path, exc)
        raise HTTPException(
            status_code=500, detail=f"Could not clear diagnostic snapshot: {exc}"
        )

    logger.info("Cleared reconciliation_refused diagnostic snapshot: %s", snap_path)
    return {"status": "cleared"}


@router.get("/api/nautilus/live/gate-status")
async def get_gate_status(session_id: Optional[str] = None) -> dict:
    """Read-only ExecutionGate status: enabled/dry_run/caps/kill-switch state.

    Sourced from the session snapshot published by the runner's publisher
    thread (never fabricated, never mutated by this endpoint). Returns
    {"status": "unavailable"} when the session is offline (including a
    stale/orphan snapshot whose heartbeat has gone quiet — JD round-1 fix F7)
    or carries no gate (e.g. the default paper path, which injects no
    ExecutionGate).
    """
    snapshot = _resolve_snapshot_for_session(session_id)
    if snapshot.get("status") == "offline":
        return {"status": "unavailable"}
    gate_status = snapshot.get("gate_status")
    if gate_status is None:
        return {"status": "unavailable"}
    return gate_status


@router.get("/api/nautilus/live/account-status")
async def get_account_status(session_id: Optional[str] = None) -> dict:
    """Read-only account balance/equity snapshot, as published by the runner.

    Sourced from the session snapshot (never fabricated, never mutated by this
    endpoint). Returns {"status": "unavailable"} when the session is offline,
    including a stale/orphan snapshot whose heartbeat has gone quiet (JD
    round-1 fix F7) — otherwise a crashed session could show CONNECTED forever.

    Field `source` tells the consumer where balance/equity came from:
    "venue" = read from the real exchange account (testnet/mainnet lanes,
    post-connect), "internal_ledger" = the strategy's internal capital
    (paper Sandbox, or a real-account read that was unavailable/failed).
    A consumer must branch on `source` before trusting the figure as real.
    """
    snapshot = _resolve_snapshot_for_session(session_id)
    if snapshot.get("status") == "offline":
        return {"status": "unavailable"}
    account_status = snapshot.get("account_status")
    if account_status is None:
        return {"status": "unavailable"}
    return account_status


# ── WebSocket endpoint ─────────────────────────────────────────────────────────

@router.websocket("/ws/nautilus/live")
async def ws_live(websocket: WebSocket) -> None:
    """Stream live engine snapshots to the frontend via WebSocket.

    Polls the snapshot file every 500ms; pushes a message only when mtime
    changes (avoids redundant JSON serialization on every tick).

    Message format:
        {"type": "snapshot", "data": {...}}  — motor running, exit_wedged, OR
                                                a reconciliation_refused
                                                diagnostic (JD round-2 NEW-1:
                                                pass through so the refusal
                                                reason is not masked as offline)
        {"type": "offline"}                  — motor not running / file absent
                                                / stale-orphan snapshot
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

            if snapshot.get("status") == "reconciliation_refused":
                # A deliberate mainnet arm-refusal diagnostic, not a stale/dead
                # node — _snapshot_is_fresh() returns False for it (it is not in
                # _ALIVE_STATUSES by design; broadening _ALIVE_STATUSES would
                # wrongly mark it "alive" everywhere else). Pass the snapshot
                # through unchanged so the operator sees the refusal reason
                # instead of a misleading "ENGINE OFFLINE".
                if file_changed or last_status != "reconciliation_refused":
                    last_status = "reconciliation_refused"
                    await websocket.send_json({"type": "snapshot", "data": snapshot})
                continue

            if not _snapshot_is_fresh(snapshot):
                # Offline status OR stale/orphan snapshot (frozen data on disk).
                if last_status != "offline":
                    last_status = "offline"
                    await websocket.send_json({"type": "offline"})
                continue

            # Fresh alive snapshot (running or exit_wedged) — push on file
            # change or status transition.  Surface the real publisher-declared
            # status so the consumer sees "exit_wedged" vs "running".
            declared = snapshot.get("status", "running")
            if file_changed or last_status != declared:
                last_status = declared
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
