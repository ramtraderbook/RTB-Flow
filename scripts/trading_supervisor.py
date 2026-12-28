#!/usr/bin/env python3
"""Generic multi-node trading supervisor for RTB-Flow.

Manages N long-running strategy nodes as OS processes (one per strategy).
Per-process crash isolation: one node crashing / restarting / halting does
NOT affect the others.

No ``nautilus_trader`` imports — this module runs under system Python,
independent of the ``.venv-nautilus`` virtual environment. Only the spawned
child processes use that venv.

Config / CLI
------------
Nodes can be declared via repeated ``--node`` flags OR a ``--config``
YAML / JSON file.

``--node`` flag format::

    --node strategy=<name>[,session_id=<id>][,name=<label>][,arg=<extra>]

    # Repeat for N nodes:
    python scripts/trading_supervisor.py \\
        --node strategy=momentum_long,session_id=ml_001 \\
        --node strategy=squeeze_breakout,session_id=sb_001,arg=--capital,arg=500

``--config`` file format (YAML example)::

    nodes:
      - name: "momentum_long"          # optional — defaults to strategy
        strategy: "momentum_long"
        session_id: "ml_001"           # optional — defaults to strategy
        extra_args: []                 # optional
      - name: "squeeze_breakout"
        strategy: "squeeze_breakout"
        session_id: "sb_001"
        extra_args: ["--capital", "500"]

JSON format uses the same ``{"nodes": [...]}`` structure.

Real-trading forward-path
--------------------------
The supervisor is execution-agnostic.  A node spec may include extra_args
such as ``--testnet-exec`` (or future real flags) — these are forwarded
as-is.  Real execution (Step 5) is BLOCKED in the current build; only
paper nodes are expected.  ``--execution-mode compat_fixed_slippage`` is
NEVER forwarded (fidelity constraint).

Supervision behaviour
---------------------
- Hard crash: ``child.poll() is not None`` AND stop-file absent → restart.
- Hang: child alive but per-session ``snapshot.json`` ``heartbeat_ts``
  older than ``HEARTBEAT_STALE_S`` (imported from
  ``backend_nautilus.heartbeat_contract``, WS-independent) → kill + restart.
  A startup grace period (``STARTUP_GRACE_S``) avoids killing a node that
  has not yet written its first snapshot.
- Stop-file: ``logs/sessions/<id>/stop.request`` present → mark STOPPED,
  no restart (intentional stop).
- Backoff: 5 → 15 → 45 → 120 → cap 300 s per node, reset after
  ``STABLE_RESET_S`` (120 s) of fresh heartbeats.
- Ceiling: ``MAX_RESTARTS`` (5) crashes within ``CEILING_WINDOW_S``
  (1800 s) → node HALTED, ``gaveup.json`` written.  Other nodes continue.
  Supervisor exits only when ALL nodes are STOPPED or HALTED.
"""
from __future__ import annotations

import argparse
import json
import re
import logging
import os
import platform
import subprocess
import sys
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, List, Optional

from backend_nautilus.heartbeat_contract import HEARTBEAT_STALE_S


_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _validate_session_id(session_id: str) -> str:
    """Return a safe bare session id or raise before path construction."""
    sid = str(session_id or "")
    if (
        not _SESSION_ID_RE.fullmatch(sid)
        or sid in {".", ".."}
        or "/" in sid
        or "\\" in sid
        or os.path.isabs(sid)
    ):
        raise ValueError(f"invalid session_id: {session_id!r}")
    return sid


def _contained_child_path(root: str, *parts: str) -> str:
    """Resolve a child path and ensure it remains below root."""
    root_real = os.path.realpath(root)
    child = os.path.realpath(os.path.join(root_real, *parts))
    if os.path.commonpath([root_real, child]) != root_real:
        raise ValueError(f"session_id path escapes session root: {child}")
    return child


def _atomic_write_json(path: str, payload: dict, *, indent: int | None = 2) -> None:
    """Write JSON via same-directory temp file + os.replace."""
    target = os.path.realpath(path)
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, f".{os.path.basename(target)}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=indent)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.replace(tmp, target)
    except PermissionError:
        # Windows: os.replace can transiently fail with PermissionError if a
        # reader (e.g. the fleet API) has the target open at the exact same
        # instant. A single short retry avoids a spurious skipped write that
        # would otherwise age heartbeat_ts into a false "offline" reading.
        time.sleep(0.05)
        os.replace(tmp, target)

# ── Snapshot safety summary (S6) ─────────────────────────────────────────────
#
# Read-only view of the node's last published snapshot. Missing data stays
# None (never coerced to 0/False/"fine") and the supervisor NEVER flattens
# anything by itself — it only surfaces the exact operator command.

def _int_or_none(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _float_or_none(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and result not in (float("inf"), float("-inf")) else None


def _bool_or_none(value: Any) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _snapshot_has_open_exposure(snapshot: dict) -> bool:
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


def _flatten_command(snapshot: dict, *, fresh: bool = False) -> str | None:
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


def _fleet_safety_fields(
    snapshot: Optional[dict],
    *,
    state: "NodeState",
    heartbeat_ts: Optional[float],
) -> dict:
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
    fresh = (
        state in (NodeState.RUNNING, NodeState.STARTING)
        and heartbeat_ts is not None
        and (time.time() - heartbeat_ts) < HEARTBEAT_STALE_S
    )
    died = False
    if possible and snapshot_status != "offline":
        if state in (NodeState.RESTARTING, NodeState.HALTED, NodeState.STOPPED):
            died = True
        elif state in (NodeState.RUNNING, NodeState.STARTING) and not fresh:
            died = True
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


# ── Project root ──────────────────────────────────────────────────────────────
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)

# ── Default venv Python ───────────────────────────────────────────────────────
if platform.system() == "Windows":
    DEFAULT_VENV_PYTHON: str = os.path.join(
        PROJECT_ROOT, ".venv-nautilus", "Scripts", "python.exe"
    )
else:
    DEFAULT_VENV_PYTHON = os.path.join(
        PROJECT_ROOT, ".venv-nautilus", "bin", "python"
    )

# ── Supervision constants ─────────────────────────────────────────────────────
# HEARTBEAT_STALE_S imported from backend_nautilus.heartbeat_contract (shared constant)
STARTUP_GRACE_S: float = 30.0      # grace period after spawn for first snapshot write
STABLE_RESET_S: float = 120.0      # stable-heartbeat window to reset backoff + ceiling
MAX_RESTARTS: int = 5               # max crashes in ceiling window before HALT
CEILING_WINDOW_S: float = 1800.0   # 30-minute rolling window for restart ceiling
BACKOFF_SEQUENCE: list[float] = [5.0, 15.0, 45.0, 120.0, 300.0]
TICK_INTERVAL_S: float = 5.0       # seconds between main-loop ticks
GRACEFUL_STOP_TIMEOUT_S: float = 10.0
GRACEFUL_STOP_POLL_S: float = 0.5


# ── Node lifecycle state ──────────────────────────────────────────────────────
class NodeState(Enum):
    STARTING = "STARTING"      # spawned; waiting for first heartbeat
    RUNNING = "RUNNING"        # healthy; heartbeat fresh
    RESTARTING = "RESTARTING"  # waiting for backoff delay before next spawn
    STOPPING = "STOPPING"      # stop-file seen; waiting for process exit
    STOPPED = "STOPPED"        # intentional stop via stop-file; process exited
    HALTED = "HALTED"          # ceiling exceeded; no restart; other nodes unaffected


# ── Node specification ────────────────────────────────────────────────────────
@dataclass
class NodeSpec:
    """Declaration of a single supervised trading node."""

    name: str
    strategy: str
    session_id: str
    venv_python: str = field(default_factory=lambda: DEFAULT_VENV_PYTHON)
    extra_args: list[str] = field(default_factory=list)


# ── Per-node supervisor ───────────────────────────────────────────────────────
class NodeSupervisor:
    """Manages the lifecycle of one trading node process.

    Each instance is fully independent: crashes, restarts, halts here do
    NOT propagate to sibling ``NodeSupervisor`` instances — that is the
    central per-process isolation guarantee.

    Parameters
    ----------
    spec:
        Node specification (name, strategy, session_id, venv_python, extra_args).
    project_root:
        Absolute path to the project root (used to resolve session file paths).
    spawn_fn:
        ``Callable[[list[str]], process-like]``.  Defaults to
        ``subprocess.Popen``.  Override in tests to inject mock processes.
    read_snapshot_fn:
        ``Callable[[str], dict | None]``.  Receives the snapshot file path;
        returns the parsed JSON dict or ``None`` on missing / parse error.
        Override in tests to inject fake heartbeats.
    """

    def __init__(
        self,
        spec: NodeSpec,
        project_root: str,
        *,
        spawn_fn: Optional[Callable[[list[str]], Any]] = None,
        read_snapshot_fn: Optional[Callable[[str], Optional[dict]]] = None,
    ) -> None:
        self.spec = spec
        self._project_root = project_root
        self._spawn_fn = spawn_fn if spawn_fn is not None else self._default_spawn
        self._read_snapshot_fn = (
            read_snapshot_fn if read_snapshot_fn is not None
            else self._default_read_snapshot
        )

        # Per-session file paths (layout from PR2a)
        session_id = _validate_session_id(spec.session_id)
        sessions_root = os.path.join(project_root, "logs", "sessions")
        self._session_dir = _contained_child_path(sessions_root, session_id)
        self._snapshot_file = os.path.join(self._session_dir, "snapshot.json")
        self._stop_file = os.path.join(self._session_dir, "stop.request")
        self._gaveup_file = os.path.join(self._session_dir, "gaveup.json")
        # Fleet control (D3): request file the API writes to respawn a
        # STOPPED/HALTED node. Content-ignored — the respawn always uses the
        # declared NodeSpec only, never anything read from this file.
        self._start_file = os.path.join(self._session_dir, "start.request")

        # Process handle
        self._process: Optional[Any] = None

        # State machine
        self._state = NodeState.STARTING

        # Restart / backoff tracking
        self._spawn_time: float = 0.0
        self._restart_due_at: Optional[float] = None
        self._backoff_index: int = 0
        self._crash_timestamps: list[float] = []
        self._crash_exit_codes: list[Optional[int]] = []

        # Stable-window tracking
        self._stable_since: Optional[float] = None
        self._first_heartbeat_seen: bool = False
        self._stopping_since: Optional[float] = None

        self._log = logging.getLogger(f"trading_supervisor.node.{spec.name}")

    # ── Public properties ─────────────────────────────────────────────────────

    @property
    def state(self) -> NodeState:
        """Current lifecycle state of this node."""
        return self._state

    @property
    def name(self) -> str:
        """Node label (spec.name)."""
        return self.spec.name

    # ── Command construction ──────────────────────────────────────────────────

    @staticmethod
    def _option_name(arg: Any) -> str:
        text = str(arg)
        return text.split("=", 1)[0] if text.startswith("--") else ""

    def _mainnet_requested(self) -> bool:
        # B3-008: argparse accepts unambiguous long-option abbreviations
        # (--mainnet, --rea, ...), so detect any prefix of the two mainnet
        # aliases and of --strategy duplication, not only the full spellings.
        for arg in self.spec.extra_args:
            name = self._option_name(arg)
            if len(name) >= 3 and (
                "--real".startswith(name) or "--mainnet-exec".startswith(name)
            ):
                return True
        return False

    def _testnet_exec_requested(self) -> bool:
        # Same argparse abbreviation rule as _mainnet_requested, but plain
        # --testnet (testnet market data, simulated fills) must NOT match.
        for arg in self.spec.extra_args:
            name = self._option_name(arg)
            if len(name) > len("--testnet") and "--testnet-exec".startswith(name):
                return True
        return False

    def _validate_extra_args(self) -> None:
        for arg in self.spec.extra_args:
            name = self._option_name(arg)
            if (
                len(name) >= 3
                and "--strategy".startswith(name)
                and name != "--strategies-dir"
            ):
                raise ValueError(
                    f"[{self.spec.name}] extra_args must not repeat --strategy "
                    f"(got {arg!r}); the supervisor supplies the declared strategy "
                    f"{self.spec.strategy!r}."
                )
            if (
                len(name) >= 3
                and "--declare-daily-result".startswith(name)
            ):
                raise ValueError(
                    f"[{self.spec.name}] extra_args must not include "
                    f"--declare-daily-result (got {arg!r}); the operator supplies "
                    "a daily-result declaration explicitly when arming."
                )

    def _strategies_dir_for_validation(self) -> str:
        args = self.spec.extra_args
        for idx, arg in enumerate(args):
            if arg == "--strategies-dir" and idx + 1 < len(args):
                value = args[idx + 1]
            elif arg.startswith("--strategies-dir="):
                value = arg.split("=", 1)[1]
            else:
                continue
            return value if os.path.isabs(value) else os.path.join(self._project_root, value)
        return os.path.join(self._project_root, "backend", "signals", "strategies")

    def _validate_mainnet_strategy_scope(self) -> None:
        if not self._mainnet_requested():
            return
        from backend_nautilus.live.live_scope import mainnet_unsupported_reason
        from backend_nautilus.signals.strategy_loader import load_strategies

        strategies = load_strategies(
            self._strategies_dir_for_validation(),
            strategy_name=self.spec.strategy, strict=True,
        )
        raw_native = os.getenv("MAINNET_NATIVE_PROTECTION_ENABLED")
        native_protection_enabled = (
            isinstance(raw_native, str) and raw_native.strip().lower() == "true"
        )
        reason = mainnet_unsupported_reason(
            strategies,
            native_protection_enabled=native_protection_enabled,
        )
        if reason:
            raise ValueError(
                f"[{self.spec.name}] mainnet launch refused before spawn: {reason}"
            )

    def _validate_testnet_exec_strategy_scope(self) -> None:
        if not self._testnet_exec_requested():
            return
        from backend_nautilus.live.live_scope import testnet_exec_unsupported_reason
        from backend_nautilus.signals.strategy_loader import load_strategies

        strategies = load_strategies(
            self._strategies_dir_for_validation(),
            strategy_name=self.spec.strategy, strict=True,
        )
        reason = testnet_exec_unsupported_reason(strategies)
        if reason:
            raise ValueError(
                f"[{self.spec.name}] testnet launch refused before spawn: {reason}"
            )

    def _build_cmd(self) -> list[str]:
        """Build the command to spawn the node.

        Fidelity guard: ``--execution-mode compat_fixed_slippage`` is
        NEVER included — the supervisor blocks it even if passed in
        ``extra_args``.  The child process always uses the default
        ``nautilus_trade_fill`` path.
        """
        self._validate_extra_args()
        self._validate_mainnet_strategy_scope()
        self._validate_testnet_exec_strategy_scope()
        cmd: list[str] = [
            self.spec.venv_python,
            os.path.join(self._project_root, "scripts", "run_live_nautilus.py"),
            "--strategy", self.spec.strategy,
            "--session-id", self.spec.session_id,
        ]
        # Forward extra_args with fidelity guard (skip compat flag + its value).
        # Handles both two-token form (``--execution-mode compat_fixed_slippage``)
        # and single-token form (``--execution-mode=compat_fixed_slippage``).
        # Other ``--execution-mode=<value>`` tokens (e.g. ``nautilus_l2_fill``)
        # are forwarded unchanged.
        skip_next = False
        for idx, arg in enumerate(self.spec.extra_args):
            if skip_next:
                skip_next = False
                continue
            if arg == "--execution-mode":
                # Two-token form: --execution-mode compat_fixed_slippage
                next_val = (
                    self.spec.extra_args[idx + 1]
                    if idx + 1 < len(self.spec.extra_args)
                    else ""
                )
                if next_val == "compat_fixed_slippage":
                    self._log.warning(
                        "[%s] FIDELITY GUARD: blocked --execution-mode "
                        "compat_fixed_slippage from extra_args",
                        self.spec.name,
                    )
                    skip_next = True
                    continue
            elif arg.startswith("--execution-mode="):
                # Single-token form: --execution-mode=compat_fixed_slippage
                _val = arg.split("=", 1)[1]
                if _val == "compat_fixed_slippage":
                    self._log.warning(
                        "[%s] FIDELITY GUARD: blocked --execution-mode="
                        "compat_fixed_slippage from extra_args",
                        self.spec.name,
                    )
                    continue  # drop; do not append
                # Other --execution-mode=<X> values pass through below
            cmd.append(arg)
        return cmd

    # ── Spawn ─────────────────────────────────────────────────────────────────

    def _default_spawn(self, cmd: list[str]) -> Any:
        """Production spawn: Popen with inherited stdout/stderr."""
        return subprocess.Popen(cmd, cwd=self._project_root)

    def start(self, now: float) -> None:
        """Spawn the node process and enter STARTING state.

        If ``spawn_fn`` raises (e.g. ``FileNotFoundError`` for a bad venv path,
        ``PermissionError``, or any ``OSError``), the exception is caught here,
        ``_process`` is set to ``None``, and the node is routed through the
        normal crash path (``_on_crash``) so it enters RESTARTING (with
        per-node backoff) or HALTED (if the ceiling is hit).  The caller — and
        all sibling nodes — are never exposed to the exception.

        The per-session directory is created BEFORE the child process is spawned.
        This ensures that a /stop issued immediately after spawn (before the
        child writes its first snapshot) finds the session directory as evidence
        and can write the stop.request file. Without this, a stop during
        supervised-node startup would return ``not_running`` and be lost.
        """
        # Create the per-session directory BEFORE spawn so the API /stop endpoint
        # can find this session even before the child writes its first snapshot.
        os.makedirs(self._session_dir, exist_ok=True)

        cmd = self._build_cmd()
        self._log.info("[%s] spawn: %s", self.spec.name, " ".join(cmd))
        # Reset state before attempt so _on_crash has a consistent baseline.
        self._spawn_time = now
        self._state = NodeState.STARTING
        self._first_heartbeat_seen = False
        self._stable_since = None
        self._restart_due_at = None
        self._stopping_since = None
        try:
            from backend_nautilus.native.engine_provenance import engine_provenance
            provenance = engine_provenance()
            self._log.info("[%s] indicator_engine selection=%s artifact_sha256=%s", self.spec.name, provenance["selection"], provenance["artifact_sha256"])
            self._process = self._spawn_fn(cmd)
        except Exception as exc:
            self._log.error(
                "[%s] spawn failed (%s: %s) — routing through crash path; "
                "siblings unaffected",
                self.spec.name,
                type(exc).__name__,
                exc,
            )
            self._process = None
            self._on_crash(now, exit_code=-1)
            return
        self._clear_stale_gaveup()

    # ── Snapshot reading ──────────────────────────────────────────────────────

    def _default_read_snapshot(self, snapshot_path: str) -> Optional[dict]:
        """Read per-session snapshot.json from disk."""
        if not os.path.exists(snapshot_path):
            return None
        try:
            with open(snapshot_path, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return None

    def _heartbeat_ts_from_snapshot(self, snap: Optional[dict]) -> Optional[float]:
        """Return ``heartbeat_ts`` in SECONDS from a snapshot dict, or ``None``."""
        if not isinstance(snap, dict):
            return None
        ts = snap.get("heartbeat_ts")
        if ts is None:
            return None
        try:
            return float(ts) / 1000.0
        except (TypeError, ValueError):
            return None

    def _get_heartbeat_ts(self) -> Optional[float]:
        """Return ``heartbeat_ts`` from the per-session snapshot in SECONDS, or ``None``.

        The publisher (run_live_nautilus.py) writes ``heartbeat_ts`` in
        milliseconds (``int(time.time() * 1000)``).  This method converts to
        seconds so the result shares the same unit as ``_spawn_time`` and the
        ``now`` parameter passed to ``tick()`` (both wall-clock seconds via
        ``time.time()``).  Without this conversion the leftover-heartbeat guard
        (``heartbeat_ts < _spawn_time``) and the age comparison
        (``now - heartbeat_ts``) both produce wildly wrong results.
        """
        snap = self._read_snapshot_fn(self._snapshot_file)
        return self._heartbeat_ts_from_snapshot(snap)

    def _snapshot_status(self) -> Optional[str]:
        """Return the publisher-declared status from the snapshot, or ``None``."""
        snap = self._read_snapshot_fn(self._snapshot_file)
        if snap is None:
            return None
        return snap.get("status")

    # ── Stop-file check ───────────────────────────────────────────────────────

    def _stop_file_exists(self) -> bool:
        return os.path.exists(self._stop_file)

    def _clear_stale_gaveup(self) -> None:
        """Remove stale halt marker after a successful new child spawn."""
        try:
            if os.path.exists(self._gaveup_file):
                os.unlink(self._gaveup_file)
                self._log.info(
                    "[%s] cleared stale gaveup.json after successful spawn",
                    self.spec.name,
                )
        except Exception as exc:
            self._log.warning(
                "[%s] could not clear stale gaveup.json after spawn: %s",
                self.spec.name,
                exc,
            )

    def request_stop(self) -> None:
        """Request graceful shutdown via the per-session stop file."""
        os.makedirs(self._session_dir, exist_ok=True)
        with open(self._stop_file, "w", encoding="utf-8") as fh:
            fh.write("stop\n")

    # ── Fleet control: start.request (D3) ─────────────────────────────────────

    def to_fleet_dict(self) -> dict:
        """Serializable per-node entry for the fleet state file (D2).

        Read-only telemetry for the fleet API — never mutated by anything
        other than this supervisor process.

        ``heartbeat_ts`` is the per-NODE heartbeat (seconds, via
        ``_get_heartbeat_ts()`` reading this node's ``snapshot.json``) — NOT
        to be confused with the supervisor-level ``heartbeat_ts`` published
        at the top of the fleet state payload. Without a per-node value the
        fleet UI's AGE column has no data to render (it cannot use the
        supervisor-level heartbeat, which reflects the supervisor's own tick
        loop, not any individual child process). ``None`` when no snapshot
        has been written yet (e.g. STARTING before first heartbeat, or
        STOPPED/HALTED with no session ever recorded).
        """
        snapshot = self._read_snapshot_fn(self._snapshot_file)
        heartbeat_ts = self._heartbeat_ts_from_snapshot(snapshot)
        safety = _fleet_safety_fields(
            snapshot, state=self._state, heartbeat_ts=heartbeat_ts,
        )
        return {
            "name": self.spec.name,
            "strategy": self.spec.strategy,
            "session_id": self.spec.session_id,
            "state": self._state.value,
            "restarts_in_window": len(self._crash_timestamps),
            "backoff_index": self._backoff_index,
            "restart_due_at": self._restart_due_at,
            "last_exit_code": (
                self._crash_exit_codes[-1] if self._crash_exit_codes else None
            ),
            "heartbeat_ts": heartbeat_ts,
            **safety,
        }

    def _discard_stale_start_request(self) -> None:
        """Unlink a ``start.request`` observed while the node is non-terminal.

        See the call site in ``tick()`` for the time-bomb rationale: a
        start.request is only meaningful (fresh operator intent) when the
        node is terminal AT THE TICK it is observed. Discarding it here is
        the supervisor-side half of the defense-in-depth fix (paired with
        the fleet API's 409 on a non-terminal node).
        """
        if not os.path.exists(self._start_file):
            return
        self._log.info(
            "[%s] discarding stale start.request observed while node is %s "
            "(non-terminal) — only honored when the node is terminal at the "
            "tick it is observed",
            self.spec.name,
            self._state.value,
        )
        try:
            os.unlink(self._start_file)
        except Exception as exc:
            self._log.warning(
                "[%s] could not remove stale start.request: %s",
                self.spec.name,
                exc,
            )

    def _handle_start_request(self, now: float) -> None:
        """Consume a ``start.request`` for a STOPPED/HALTED node (design D3).

        Content-ignored file: presence alone triggers a respawn using ONLY
        the declared ``NodeSpec`` — the request file can never inject flags
        or escalate to a different strategy/mode.

        Stop-wins precedence (fail-safe): if ``stop.request`` also exists,
        the start request is discarded and the node remains in its terminal
        state. An explicit operator restart (no coexisting stop.request)
        clears the crash ceiling — this is an accepted, conscious override
        of the halt (see design D3 / D5 risk notes).
        """
        if not os.path.exists(self._start_file):
            return

        if self._stop_file_exists():
            self._log.info(
                "[%s] start.request present but stop.request also present — "
                "stop wins; discarding start.request",
                self.spec.name,
            )
            try:
                os.unlink(self._start_file)
            except Exception as exc:
                self._log.warning(
                    "[%s] could not remove start.request: %s", self.spec.name, exc
                )
            return

        self._log.info(
            "[%s] start.request detected on %s node — respawning declared "
            "spec (operator override clears crash ceiling)",
            self.spec.name,
            self._state.value,
        )
        try:
            os.unlink(self._start_file)
        except Exception as exc:
            self._log.warning(
                "[%s] could not remove start.request: %s", self.spec.name, exc
            )
        # Explicit operator start/restart clears the ceiling — fresh window.
        self._crash_timestamps = []
        self._crash_exit_codes = []
        self._backoff_index = 0
        self._restart_due_at = None
        self.start(now)

    # ── Crash / halt handling ─────────────────────────────────────────────────

    def _on_crash(self, now: float, exit_code: Optional[int] = None) -> None:
        """Handle a detected crash: kill if still alive, then restart or halt."""
        # Kill child if still alive (hang / hard crash detected after poll)
        if self._process is not None and self._process.poll() is None:
            try:
                self._process.kill()
                self._log.warning("[%s] killed hung process", self.spec.name)
            except Exception as exc:
                self._log.warning("[%s] kill failed: %s", self.spec.name, exc)

        # Rolling-window ceiling accounting
        self._crash_timestamps = [
            t for t in self._crash_timestamps if (now - t) <= CEILING_WINDOW_S
        ]
        self._crash_timestamps.append(now)
        self._crash_exit_codes.append(exit_code)

        self._log.error(
            "[%s] crash detected (exit_code=%s) — crashes in window: %d / %d",
            self.spec.name,
            exit_code,
            len(self._crash_timestamps),
            MAX_RESTARTS,
        )

        if len(self._crash_timestamps) >= MAX_RESTARTS:
            self._halt(now)
            return

        # Schedule per-node restart with exponential backoff
        delay = BACKOFF_SEQUENCE[min(self._backoff_index, len(BACKOFF_SEQUENCE) - 1)]
        self._backoff_index = min(self._backoff_index + 1, len(BACKOFF_SEQUENCE) - 1)
        self._restart_due_at = now + delay
        self._state = NodeState.RESTARTING
        self._stable_since = None
        self._first_heartbeat_seen = False
        self._log.warning(
            "[%s] restart scheduled in %.0f s (backoff index=%d / cap=%.0f s)",
            self.spec.name,
            delay,
            self._backoff_index - 1,
            BACKOFF_SEQUENCE[-1],
        )

    def _halt(self, now: float) -> None:
        """Enter HALTED state: write gaveup.json, log CRITICAL, stop supervising."""
        self._state = NodeState.HALTED
        last_exit = self._crash_exit_codes[-1] if self._crash_exit_codes else None
        payload = {
            "node": self.spec.name,
            "strategy": self.spec.strategy,
            "session_id": self.spec.session_id,
            "restarts": len(self._crash_timestamps),
            "timestamps": list(self._crash_timestamps),
            "last_exit_code": last_exit,
            "halted_at": now,
        }
        try:
            _atomic_write_json(self._gaveup_file, payload)
        except Exception as exc:
            self._log.error(
                "[%s] could not write gaveup.json: %s", self.spec.name, exc
            )
        self._log.critical(
            "[%s] HALTED — exceeded %d crashes in %.0f s window.  "
            "Details: %s.  Other nodes continue.",
            self.spec.name,
            MAX_RESTARTS,
            CEILING_WINDOW_S,
            self._gaveup_file,
        )

    # ── Stable-window reset ───────────────────────────────────────────────────

    def _update_on_fresh_heartbeat(self, now: float) -> None:
        """Update state machine on a fresh (non-stale) heartbeat."""
        if not self._first_heartbeat_seen:
            self._first_heartbeat_seen = True
            self._log.info("[%s] first heartbeat received", self.spec.name)
        if self._state == NodeState.STARTING:
            self._state = NodeState.RUNNING

        # Stable-window tracking
        if self._stable_since is None:
            self._stable_since = now
        elif (now - self._stable_since) >= STABLE_RESET_S:
            if self._backoff_index > 0 or self._crash_timestamps:
                self._log.info(
                    "[%s] stable for %.0f s — resetting backoff and crash counter",
                    self.spec.name,
                    now - self._stable_since,
                )
                self._backoff_index = 0
                self._crash_timestamps = []
                self._crash_exit_codes = []
            self._stable_since = now  # slide window to avoid repeated resets

    # ── Main tick ─────────────────────────────────────────────────────────────

    def tick(self, now: float) -> None:
        """Single supervision step for this node.

        Must be called periodically (every ``TICK_INTERVAL_S`` seconds by the
        outer loop).  Advances the state machine: checks stop-file, hard crash,
        hang, backoff expiry, stable reset.

        Parameters
        ----------
        now:
            Current wall-clock time (seconds since epoch).  Accepting ``now``
            as a parameter makes this testable without injecting ``time.time``.
        """
        # ── Terminal states — check for an operator start.request (D3) ──────
        if self._state in (NodeState.HALTED, NodeState.STOPPED):
            self._handle_start_request(now)
            return

        # ── Stale start.request while non-terminal (time-bomb guard) ────────
        # A start.request is ONLY honored when observed while the node is
        # terminal (branch above). If it is seen here — while the node is
        # STARTING/RUNNING/RESTARTING/STOPPING — it is stale evidence of a
        # prior double-click / retried POST /start (the fleet API already
        # rejects a fresh POST /start against a non-terminal node with 409,
        # but this defends the supervisor even if that guard is bypassed or
        # the file was dropped some other way). Discarding it here prevents
        # it from surviving into a LATER terminal transition (e.g. a crash
        # ceiling HALT), where it would otherwise auto-respawn the node and
        # silently clear the halt with no fresh operator intent.
        self._discard_stale_start_request()

        # ── Intentional stop-file ─────────────────────────────────────────────
        if self._stop_file_exists():
            if self._process is None or self._process.poll() is not None:
                self._log.info(
                    "[%s] stop.request detected and process exited — marking STOPPED; no restart",
                    self.spec.name,
                )
                self._state = NodeState.STOPPED
                self._stopping_since = None
            else:
                if self._state != NodeState.STOPPING:
                    self._log.info(
                        "[%s] stop.request detected — waiting for process exit",
                        self.spec.name,
                    )
                    self._stopping_since = now
                elif self._stopping_since is None:
                    self._stopping_since = now
                self._state = NodeState.STOPPING
                if (now - self._stopping_since) >= GRACEFUL_STOP_TIMEOUT_S:
                    try:
                        self._process.kill()
                        self._log.warning(
                            "[%s] graceful stop timeout exceeded — killed live process",
                            self.spec.name,
                        )
                    except Exception as exc:
                        self._log.warning("[%s] stop-timeout kill failed: %s", self.spec.name, exc)
            return

        # ── STOPPING remains intentional even if child removed stop.request ─────
        if self._state == NodeState.STOPPING:
            if self._process is None or self._process.poll() is not None:
                self._log.info(
                    "[%s] stopping process exited after stop.request removal — marking STOPPED; no restart",
                    self.spec.name,
                )
                self._state = NodeState.STOPPED
                self._stopping_since = None
            else:
                if self._stopping_since is None:
                    self._stopping_since = now
                if (now - self._stopping_since) >= GRACEFUL_STOP_TIMEOUT_S:
                    try:
                        self._process.kill()
                        self._log.warning(
                            "[%s] graceful stop timeout exceeded after stop.request removal — killed live process",
                            self.spec.name,
                        )
                    except Exception as exc:
                        self._log.warning("[%s] stop-timeout kill failed: %s", self.spec.name, exc)
            return

        # ── Waiting for backoff delay to elapse ──────────────────────────────
        if self._state == NodeState.RESTARTING:
            if self._restart_due_at is not None and now >= self._restart_due_at:
                self._log.info(
                    "[%s] backoff elapsed — spawning restart", self.spec.name
                )
                self.start(now)
            return  # don't check crash/hang while waiting for backoff

        # ── Hard crash: process has exited without stop-file ─────────────────
        if self._process is not None and self._process.poll() is not None:
            exit_code = self._process.poll()
            self._log.error(
                "[%s] hard crash — process exited with code %s",
                self.spec.name,
                exit_code,
            )
            self._on_crash(now, exit_code=exit_code)
            return

        # ── Hang check: child alive, check heartbeat freshness ───────────────
        heartbeat_ts = self._get_heartbeat_ts()

        # Treat a heartbeat that predates this process's spawn_time as absent.
        # On auto-restart a leftover snapshot.json from the previous session
        # carries an old heartbeat_ts.  If we accepted it, the node would be
        # killed within the first tick because age > HEARTBEAT_STALE_S —
        # creating a restart-kill loop before the new process can write its
        # first snapshot.  The spawn-time comparison is race-free: no new
        # process can write a heartbeat_ts equal to or after _spawn_time until
        # it actually starts up.
        if heartbeat_ts is not None and heartbeat_ts < self._spawn_time:
            heartbeat_ts = None  # leftover from previous session — ignore

        if heartbeat_ts is None:
            if not self._first_heartbeat_seen:
                # Startup grace: allow time for node to write its first snapshot
                elapsed = now - self._spawn_time
                if elapsed < STARTUP_GRACE_S:
                    return  # still within grace period — wait
                # Grace expired without a snapshot → treat as hang
                self._log.error(
                    "[%s] hang — no snapshot after %.0f s (grace=%.0f s)",
                    self.spec.name,
                    elapsed,
                    STARTUP_GRACE_S,
                )
            else:
                # Had heartbeats before; snapshot now missing → hang
                self._log.error(
                    "[%s] hang — snapshot disappeared after initial heartbeat",
                    self.spec.name,
                )
            self._on_crash(now)
            return

        age = now - heartbeat_ts
        if age > HEARTBEAT_STALE_S:
            self._log.error(
                "[%s] hang — heartbeat stale %.1f s > %.0f s threshold; killing",
                self.spec.name,
                age,
                HEARTBEAT_STALE_S,
            )
            self._on_crash(now)
            return

        # ── All checks passed: fresh heartbeat ───────────────────────────────
        # Surface exit-wedge alert: publisher heartbeat is alive but native exit
        # orders are jammed.  The operator MUST be alerted — supervisor does NOT
        # auto-kill (kill could orphan an open exchange position).
        declared_status = self._snapshot_status()
        if declared_status == "exit_wedged":
            self._log.warning(
                "[%s] EXIT_WEDGED — node heartbeat is alive but native exit "
                "rejections exceeded ceiling; operator intervention required",
                self.spec.name,
            )
        self._update_on_fresh_heartbeat(now)


# ── Multi-node trading supervisor ─────────────────────────────────────────────
class TradingSupervisor:
    """Orchestrates a list of ``NodeSupervisor`` instances.

    Per-process isolation guarantee: one node HALTED or STOPPED does not
    affect siblings.  The supervisor loop exits only when ALL nodes are
    in a terminal state (STOPPED or HALTED).

    Parameters
    ----------
    node_supervisors:
        Pre-built list of ``NodeSupervisor`` instances.
    """

    def __init__(self, node_supervisors: list[NodeSupervisor]) -> None:
        self._supervisors = node_supervisors
        self._log = logging.getLogger("trading_supervisor")

    @classmethod
    def create(
        cls,
        specs: list[NodeSpec],
        project_root: str,
        *,
        spawn_fn: Optional[Callable[[list[str]], Any]] = None,
        read_snapshot_fn: Optional[Callable[[str], Optional[dict]]] = None,
    ) -> "TradingSupervisor":
        """Factory: build a TradingSupervisor from node specs.

        Parameters
        ----------
        specs:
            List of ``NodeSpec`` declarations.
        project_root:
            Absolute path to the project root.
        spawn_fn / read_snapshot_fn:
            Shared overrides for all nodes (primarily for testing).
            In production, leave as ``None`` to use real subprocess / disk IO.
        """
        supervisors = [
            NodeSupervisor(
                spec,
                project_root,
                spawn_fn=spawn_fn,
                read_snapshot_fn=read_snapshot_fn,
            )
            for spec in specs
        ]
        return cls(supervisors)

    # ── Accessor ──────────────────────────────────────────────────────────────

    @property
    def nodes(self) -> list[NodeSupervisor]:
        """All managed NodeSupervisor instances."""
        return self._supervisors

    # ── Lifecycle helpers ─────────────────────────────────────────────────────

    def start_all(self, now: float) -> None:
        """Spawn all node processes.

        Each ``NodeSupervisor.start()`` call is guarded by a try/except so that
        a non-spawn bootstrap error in one node (e.g. an unexpected exception
        in ``_build_cmd`` or pre-spawn state setup) cannot prevent sibling
        nodes from starting.  Spawn errors raised *inside* ``start()`` are
        already caught there; this guard covers exceptions that escape
        ``start()`` entirely.
        """
        for ns in self._supervisors:
            try:
                ns.start(now)
            except Exception as exc:
                self._log.error(
                    "[%s] unexpected bootstrap error in start_all — "
                    "siblings continue: %s: %s",
                    ns.name,
                    type(exc).__name__,
                    exc,
                )

    def tick_all(self, now: float) -> None:
        """Run one supervision tick for every node (per-process isolated).

        Each per-node ``tick()`` is guarded by a try/except so that an
        unexpected exception in one node's tick never prevents sibling nodes
        from being ticked.  This is belt-and-suspenders alongside the
        spawn-exception handling in ``NodeSupervisor.start()``; together they
        guarantee that no single node can bring down the supervision loop.
        """
        for ns in self._supervisors:
            try:
                ns.tick(now)
            except Exception as exc:
                self._log.error(
                    "[%s] unexpected exception in tick — skipping to protect "
                    "sibling nodes: %s: %s",
                    ns.name,
                    type(exc).__name__,
                    exc,
                )
        self.write_fleet_state(now)

    def all_terminal(self) -> bool:
        """Return True when all nodes are STOPPED or HALTED."""
        return all(
            ns.state in (NodeState.HALTED, NodeState.STOPPED)
            for ns in self._supervisors
        )

    def _loop_should_continue(self, hold: bool) -> bool:
        """Main-loop continuation predicate (design D4).

        ``hold=False`` (default) is byte-identical to the pre-fleet-control
        behaviour: the loop exits once all nodes are terminal. ``hold=True``
        keeps the supervisor idle-ticking so a ``start.request`` (D3) can
        still reach a STOPPED/HALTED node — otherwise the process would have
        already exited before fleet control could restart anything.
        """
        return hold or not self.all_terminal()

    # ── Fleet state publisher (D2) ────────────────────────────────────────────

    def _fleet_state_path(self) -> str:
        """Resolve ``logs/fleet/supervisor_state.json`` under this fleet's project root."""
        root = self._supervisors[0]._project_root if self._supervisors else PROJECT_ROOT
        return os.path.join(root, "logs", "fleet", "supervisor_state.json")

    def write_fleet_state(self, now: float) -> None:
        """Publish fleet-wide state to disk (design D2).

        Written via the shared ``_atomic_write_json`` helper so the fleet API
        (a stateless file-bus reader) can discover declared nodes and their
        state without ever talking to this process directly. Best-effort: a
        write failure is logged, never raised (must not crash supervision).
        """
        payload = {
            "supervisor_pid": os.getpid(),
            "heartbeat_ts": now,
            "nodes": [ns.to_fleet_dict() for ns in self._supervisors],
        }
        try:
            _atomic_write_json(self._fleet_state_path(), payload)
        except Exception as exc:
            self._log.warning("could not write fleet state: %s", exc)

    def request_stop_all(self) -> None:
        """Write stop.request for every live supervised node."""
        for ns in self._supervisors:
            if ns.state in (NodeState.HALTED, NodeState.STOPPED):
                continue
            try:
                ns.request_stop()
            except Exception as exc:
                self._log.warning(
                    "[%s] stop.request write failed: %s", ns.name, exc
                )

    def wait_for_graceful_stop(self, timeout_s: float = GRACEFUL_STOP_TIMEOUT_S) -> None:
        """Poll nodes for a bounded window after stop.request before kill fallback."""
        deadline = time.time() + timeout_s
        while True:
            now = time.time()
            self.tick_all(now)
            if self.all_terminal() or now >= deadline:
                return
            time.sleep(min(GRACEFUL_STOP_POLL_S, max(deadline - now, 0.0)))

    def kill_live_processes(self) -> None:
        """Kill only still-live survivor processes after graceful stop timeout."""
        for ns in self._supervisors:
            if (
                ns._process is not None
                and ns._process.poll() is None
                and ns.state != NodeState.HALTED
            ):
                try:
                    ns._process.kill()
                except Exception:
                    pass

    # ── Main blocking loop ────────────────────────────────────────────────────

    def run(self, *, hold: bool = False) -> None:
        """Block until all nodes are terminal (STOPPED or HALTED).

        Sets up file + stdout logging, starts all nodes, then ticks every
        ``TICK_INTERVAL_S`` seconds.  Handles ``KeyboardInterrupt`` gracefully.

        Parameters
        ----------
        hold:
            Design D4. Default ``False`` preserves the exact historical
            behaviour: the loop exits once every node is terminal. ``True``
            keeps the supervisor idle-ticking after all nodes go terminal so
            fleet control can still respawn a STOPPED/HALTED node via
            ``start.request`` (D3) — without this the process would have
            already exited.
        """
        _setup_logging(PROJECT_ROOT)
        now = time.time()
        self._log.info(
            "Trading supervisor starting — %d node(s): %s%s",
            len(self._supervisors),
            ", ".join(ns.name for ns in self._supervisors),
            " (--hold: idling for fleet control after all-terminal)" if hold else "",
        )
        self.start_all(now)
        self.write_fleet_state(now)
        try:
            while self._loop_should_continue(hold):
                time.sleep(TICK_INTERVAL_S)
                now = time.time()
                self.tick_all(now)
        except KeyboardInterrupt:
            self._log.info(
                "Supervisor interrupted by user — requesting graceful per-session stops"
            )
            self.request_stop_all()
            self.wait_for_graceful_stop()
            self.kill_live_processes()
        self._log.info(
            "Supervisor exiting — final states: %s",
            {ns.name: ns.state.value for ns in self._supervisors},
        )


# ── Logging setup ─────────────────────────────────────────────────────────────

def _setup_logging(project_root: str) -> None:
    """Configure root logger to file + stdout with ISO timestamps."""
    log_dir = os.path.join(project_root, "logs")
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "trading_supervisor.log")
    fmt = "%(asctime)s [%(name)s] %(levelname)s %(message)s"
    datefmt = "%Y-%m-%dT%H:%M:%S"
    handlers: list[logging.Handler] = [
        logging.FileHandler(log_file, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ]
    logging.basicConfig(level=logging.INFO, format=fmt, datefmt=datefmt, handlers=handlers)


# ── CLI parsing helpers ───────────────────────────────────────────────────────

def _parse_node_arg(node_str: str) -> NodeSpec:
    """Parse a single ``--node`` CLI flag value into a ``NodeSpec``.

    Format: ``strategy=<name>[,session_id=<id>][,name=<label>][,arg=<extra>]``

    ``arg=`` pairs accumulate into ``extra_args`` in order.
    """
    parts = node_str.split(",")
    kv: dict[str, str] = {}
    extra_args: list[str] = []
    for part in parts:
        if "=" in part:
            k, _, v = part.partition("=")
            k = k.strip()
            if k == "arg":
                extra_args.append(v)
            else:
                kv[k] = v.strip()
    strategy = kv.get("strategy") or kv.get("name", "")
    if not strategy:
        raise ValueError(
            f"--node value must include strategy=<name>: got '{node_str}'"
        )
    name = kv.get("name", strategy)
    session_id = kv.get("session_id", strategy)
    venv_python = kv.get("venv_python", DEFAULT_VENV_PYTHON)
    return NodeSpec(
        name=name,
        strategy=strategy,
        session_id=session_id,
        venv_python=venv_python,
        extra_args=extra_args,
    )


def _load_config(config_path: str) -> list[NodeSpec]:
    """Load node specs from a YAML or JSON file.

    Expected structure::

        nodes:
          - strategy: "my_strategy"
            session_id: "my_session"    # optional
            name: "label"               # optional
            extra_args: []              # optional

    Raises explicit, operator-friendly errors for:
    - Missing PyYAML on .yaml/.yml files (never falls back to JSON silently).
    - Parse failures (includes path and format).
    - Root is not a mapping/object.
    - Missing or non-list ``nodes`` key.
    - Node entry is not a mapping/object.
    - Node missing or invalid ``strategy`` (must be a non-empty string).
    - Optional ``extra_args`` is not a list when present.
    """
    ext = os.path.splitext(config_path)[1].lower()

    with open(config_path, encoding="utf-8") as fh:
        content = fh.read()

    if ext in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore
        except ImportError:
            raise ImportError(
                f"PyYAML is required to read YAML supervisor config "
                f"'{config_path}'. Install it with: pip install pyyaml"
            )
        try:
            data = yaml.safe_load(content)
        except Exception as exc:
            raise ValueError(
                f"Failed to parse YAML config '{config_path}': {exc}"
            ) from exc
    else:
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise json.JSONDecodeError(
                f"Failed to parse JSON config '{config_path}': {exc.msg}",
                exc.doc,
                exc.pos,
            ) from exc

    if not isinstance(data, dict):
        raise ValueError(
            f"Config '{config_path}' root must be a mapping/object, "
            f"got {type(data).__name__}"
        )

    nodes_list = data.get("nodes")
    if nodes_list is None:
        raise ValueError(
            f"Config '{config_path}' is missing required 'nodes' key"
        )
    if not isinstance(nodes_list, list):
        raise ValueError(
            f"Config '{config_path}': 'nodes' must be a list, "
            f"got {type(nodes_list).__name__}"
        )

    specs: list[NodeSpec] = []
    for idx, item in enumerate(nodes_list):
        if not isinstance(item, dict):
            raise ValueError(
                f"Config '{config_path}': nodes[{idx}] must be a "
                f"mapping/object, got {type(item).__name__}"
            )

        strategy = item.get("strategy")
        if not strategy or not isinstance(strategy, str) or not strategy.strip():
            raise ValueError(
                f"Config '{config_path}': nodes[{idx}] missing or invalid "
                f"'strategy' field (must be a non-empty string)"
            )

        name = item.get("name", strategy)
        session_id = item.get("session_id", strategy)
        venv_python = item.get("venv_python", DEFAULT_VENV_PYTHON)

        extra_args = item.get("extra_args", [])
        if not isinstance(extra_args, list):
            raise ValueError(
                f"Config '{config_path}': nodes[{idx}] 'extra_args' "
                f"must be a list, got {type(extra_args).__name__}"
            )
        # P2: validate extra_args elements are all strings
        for arg_idx, arg in enumerate(extra_args):
            if not isinstance(arg, str):
                raise ValueError(
                    f"Config '{config_path}': nodes[{idx}] 'extra_args' "
                    f"[{arg_idx}] must be a string, got {type(arg).__name__}"
                )

        # P2: validate optional fields are non-empty strings when explicitly provided.
        # name and session_id default to strategy (already validated).
        # venv_python defaults to DEFAULT_VENV_PYTHON (always a valid string).
        for _field, _value in [
            ("name", name),
            ("session_id", session_id),
            ("venv_python", venv_python),
        ]:
            if not isinstance(_value, str) or not _value.strip():
                raise ValueError(
                    f"Config '{config_path}': nodes[{idx}] '{_field}' field "
                    f"must be a non-empty string, got {_value!r}"
                )

        specs.append(
            NodeSpec(
                name=name,
                strategy=strategy,
                session_id=session_id,
                venv_python=venv_python,
                extra_args=extra_args if isinstance(extra_args, list) else [],
            )
        )
    return specs


# ── Entrypoint ────────────────────────────────────────────────────────────────

def _build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser (extracted for direct test coverage)."""
    parser = argparse.ArgumentParser(
        description="RTB-Flow generic multi-node trading supervisor.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--node",
        action="append",
        dest="nodes",
        default=[],
        metavar="strategy=<name>[,session_id=<id>][,arg=...]",
        help=(
            "Declare a node. Repeat for N nodes. "
            "Format: strategy=<name>[,session_id=<id>][,name=<label>][,arg=<extra_arg>]"
        ),
    )
    parser.add_argument(
        "--config",
        default=None,
        metavar="PATH",
        help="Path to a YAML or JSON file with a 'nodes' list.",
    )
    parser.add_argument(
        "--hold",
        action="store_true",
        default=False,
        help=(
            "Keep the supervisor process alive (idle-ticking) after ALL nodes "
            "go terminal, instead of exiting. Required for fleet control's "
            "start.request to be able to respawn a stopped/halted node — "
            "without it, the process would already have exited. Default OFF "
            "preserves the historical exit-on-all-terminal behaviour exactly."
        ),
    )
    return parser


def main() -> None:
    """CLI entrypoint."""
    parser = _build_arg_parser()
    args = parser.parse_args()

    specs: list[NodeSpec] = []
    if args.config:
        specs.extend(_load_config(args.config))
    for node_str in (args.nodes or []):
        specs.append(_parse_node_arg(node_str))

    if not specs:
        parser.error(
            "No nodes declared.  Use --node strategy=<name> or --config <file>."
        )

    supervisor = TradingSupervisor.create(specs, PROJECT_ROOT)
    supervisor.run(hold=args.hold)


if __name__ == "__main__":
    main()
