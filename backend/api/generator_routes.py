"""
Endpoints REST del Generador de Estrategias — RTB-Flow v1.0

Prefijo: /api/generator
13 endpoints: run, run-manual, validate-yaml, stop, status, runs, runs/{id},
              runs/{id}/strategies, strategies/{id}, strategies/{id}/yaml,
              strategies/{id}/save, strategies/{id}/promote, catalog
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import math
import os
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_serializer, model_validator
import yaml

from backend.signals.semantic_validator import (
    load_semantic_catalog,
    validate_strategy_semantics,
)
from backend.signals.strategy_validator import validate_strategy_dict_with_catalog
from backend.utils.logger import get_logger
from backend.generator.llm_designer.indicator_catalog import build_allowed_catalog_from_registry
from backend.generator.nautilus_indicator_gate import (
    find_unsupported_nautilus_indicators,
    build_unsupported_error_message,
)
from backend.generator.storage import BATCH_LAUNCH_LEASE_SECONDS as _BATCH_LAUNCH_LEASE_SECONDS
from backend.generator.engine_policy import (
    LEGACY_ENGINE_RETIRED_MSG,
    is_legacy_engine_requested,
)
from backend.generator.run_execution import apply_run_execution, normalize_run_execution
from backend.generator.strategy_intent import (
    STRATEGY_BRIEF_MAX_LENGTH,
    StrategyIntent,
    StrategyRequest,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/api/generator", tags=["generator"])

# RTB-Flow-v1.0/ — same depth pattern as backend_nautilus/api/backtest_routes.py's
# _PROJECT_ROOT (backend/api/generator_routes.py -> backend/api -> backend -> root).
# Used ONLY by the Gate 6C robustness-receipt wiring below to resolve the shared
# `results/` directory the scenarios sweep writes into.
_PROJECT_ROOT = Path(__file__).parent.parent.parent
_RESULTS_DIR = _PROJECT_ROOT / "results"

# Run states that stop_run treats as already-terminal (no-op stop). A run marked
# with any OTHER status (e.g. the legacy 'failed' — see FIX #5) would be seen as
# still-active and could not be stopped/recognized, hence this is the single
# source of truth for terminal recognition (imported by tests to prevent drift).
TERMINAL_RUN_STATUSES = ("completed", "stopped", "error")

# FIX B1: profit_factor / sortino_ratio are intentionally kept as float('inf') in
# metrics.json / the DB for a zero-loss / zero-downside strategy — that is the BEST
# case, not missing data. But this HTTP boundary serializes the strategy dict via
# FastAPI/Pydantic, which converts inf -> null in the JSON. The frontend then reads
# null and colors the cell RED (worst) and sorts it to the bottom — a best-PF
# strategy renders as the worst. We replace non-finite profit_factor/sortino values
# with a documented, large, FINITE sentinel so the JSON is valid, unambiguous and
# sortable; the frontend maps the sentinel back to "∞" + top-tier green (ResultsTable).
# This ONLY affects the API->UI path. The metrics.json FILE and the WFO/loader path
# keep the real inf (they read it in Python via json.load, by design — see B4).
_INF_METRIC_SENTINEL = 1e12
_INF_METRIC_KEYS = ("profit_factor", "sortino_ratio", "sortino")
# Nested blobs (a parsed dict OR a raw JSON string, depending on the endpoint) that
# may carry the same non-finite metrics: the detail/list endpoints use `fitness_json`,
# the LLM iterations endpoint uses `fitness_breakdown_json`, the LLM top endpoint uses
# `metrics`. All are sanitized with the same helper + sentinel.
_METRIC_BLOB_KEYS = ("fitness_json", "fitness_breakdown_json", "metrics")


def _coerce_metric_scalar(value: Any) -> Any:
    """Map a single value to a JSON-safe, UI-friendly form.

    - bool: passthrough (a bool is an int subclass; must never be coerced).
    - +inf -> +sentinel, -inf -> -sentinel: best/worst case, kept finite and sortable.
    - NaN -> None (FIX 6a): a NaN profit_factor/sortino is an upstream COMPUTATION
      ERROR, not a "-∞ worst" value. Coercing it to None renders as "—"/missing in
      the UI instead of mislabeling it as the worst possible strategy.
    - every other value (finite numbers included): unchanged → behavior identical.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        try:
            f = float(value)
        except (OverflowError, ValueError):
            return _INF_METRIC_SENTINEL
        if math.isnan(f):
            return None
        if math.isinf(f):
            return _INF_METRIC_SENTINEL if f > 0 else -_INF_METRIC_SENTINEL
    return value


def _coerce_deep(obj: Any) -> Any:
    """Recursively coerce every non-finite float within a nested structure (FIX 6b).

    A stray Infinity/NaN in ANY field of a fitness blob would otherwise make the
    frontend `JSON.parse` throw and silently drop the whole object (including the
    liquidated flag). Walk dicts/lists and coerce all non-finite floats. Never raises.
    """
    if isinstance(obj, dict):
        return {k: _coerce_deep(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_coerce_deep(v) for v in obj]
    return _coerce_metric_scalar(obj)


def _sanitize_inf_metrics(strategy: dict) -> dict:
    """Replace non-finite profit_factor/sortino with a finite sentinel for the UI.

    Sanitizes BOTH the top-level metric keys and the same keys nested inside the
    metric blobs (`fitness_json`, `fitness_breakdown_json`, `metrics`), each of which
    may be a parsed dict or a raw JSON string depending on the endpoint. Inside a blob
    the coercion is recursive (FIX 6b) so a stray non-finite anywhere can't break the
    frontend JSON.parse. Finite values are passed through untouched. Returns a shallow
    copy; the input dict is NOT mutated. See the module-level FIX B1 note for rationale.
    """
    if not isinstance(strategy, dict):
        return strategy

    out = dict(strategy)
    for key in _INF_METRIC_KEYS:
        if key in out:
            out[key] = _coerce_metric_scalar(out[key])

    for blob_key in _METRIC_BLOB_KEYS:
        blob = out.get(blob_key)
        if isinstance(blob, dict):
            out[blob_key] = _coerce_deep(blob)
        elif isinstance(blob, str) and blob:
            try:
                parsed = json.loads(blob)
            except (json.JSONDecodeError, ValueError):
                continue
            sanitized = _coerce_deep(parsed)
            if sanitized != parsed:
                # Re-serialize so the string no longer carries invalid `Infinity`/
                # `NaN` tokens (frontend JSON.parse would throw). allow_nan=False is
                # safe now: _coerce_deep removed every non-finite float.
                out[blob_key] = json.dumps(sanitized, allow_nan=False)
    return out


# ── Singleton references (inyectados desde main.py) ───────────────────────────

_engine: Any | None = None      # GeneratorEngine
_storage: Any | None = None     # GeneratorStorage
_ws_manager: Any | None = None  # ConnectionManager
_milestone_coordinator: Any | None = None
_coordinator_lock = threading.Lock()


def set_generator_components(engine: Any, storage: Any, ws_manager: Any) -> None:
    """Inyecta engine, storage y ws_manager desde main.py."""
    global _engine, _storage, _ws_manager, _milestone_coordinator
    with _coordinator_lock:
        _engine = engine
        _storage = storage
        _ws_manager = ws_manager
        _milestone_coordinator = None


def resolve_generator_db_path() -> str:
    """Resolve the shared Data/Lab database independently of cwd by default."""
    default = Path(__file__).resolve().parents[2] / "rtbflow.db"
    return str(Path(os.environ.get("RTB_DB_PATH") or default).resolve())


async def _record_batch_launch(storage, run_id: str, proc: subprocess.Popen) -> None:
    from backend.generator.storage import process_creation_time
    try:
        await storage.record_batch_launch_identity(run_id, proc.pid, process_creation_time(proc.pid))
    except Exception:
        logger.exception('Batch identity persistence failed for %s PID=%s; launch lease protects admission', run_id, proc.pid)


async def wait_for_generator_worker(proc: subprocess.Popen) -> int:
    """Wait without leaving a blocking executor thread behind on cancellation."""
    while (returncode := proc.poll()) is None:
        await asyncio.sleep(0.25)
    return returncode


async def cancel_generator_watcher() -> None:
    """Stop the API watcher, leaving its subprocess running."""
    global _current_task, _current_process, _current_run_id
    task = _current_task
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    _current_task = _current_process = _current_run_id = None
    tasks = list(_recovered_batch_tasks.values())
    for recovered in tasks:
        recovered.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _recovered_batch_tasks.clear()


def clear_generator_components() -> None:
    """Release Lab's singleton references after its lifespan ends."""
    global _engine, _storage, _ws_manager, _milestone_coordinator
    with _coordinator_lock:
        _engine = _storage = _ws_manager = _milestone_coordinator = None


# Recovery retries every second. Lock contention with the generation worker is normal for
# a few seconds; prolonged contention warrants diagnosis, not transaction intervention.
MILESTONE_LOCK_HEAL_AFTER_S = 300.0
_milestone_lock_since: dict[str, float] = {}
_recovery_clock = time.monotonic  # infrastructure timing only; never feeds the signal pipeline


async def _handle_persistent_lock(run_id: str) -> None:
    """Report prolonged contention without modifying another coroutine's transaction."""
    first = _milestone_lock_since.setdefault(run_id, _recovery_clock())
    elapsed = _recovery_clock() - first
    if elapsed < MILESTONE_LOCK_HEAL_AFTER_S:
        return
    conn = getattr(getattr(_storage, "_db", None), "_conn", None)
    in_tx = bool(getattr(conn, "in_transaction", False))
    logger.critical(
        "Milestone recovery for %s: persistent 'database is locked' for %.0fs; shared connection in_transaction=%s",
        run_id, elapsed, in_tx,
    )
    _milestone_lock_since[run_id] = _recovery_clock()


async def run_milestone_recovery_pass(owner: str = "api-recovery") -> list[dict[str, Any]]:
    async with _llm_start_lock:
        if _milestone_coordinator is None and _storage is not None:
            await asyncio.to_thread(_ensure_milestone_coordinator)
    if _milestone_coordinator is None or _storage is None:
        return []
    from backend.generator import milestone_runtime

    recovered = []
    for run_id in await _storage.list_nonterminal_milestones():
        try:
            recovered.append(await milestone_runtime.advance_owned_milestone(
                _milestone_coordinator, _storage, run_id, owner
            ))
            _milestone_lock_since.pop(run_id, None)
        except Exception as exc:
            logger.error("Milestone recovery failed for %s: %s", run_id, exc)
            if isinstance(exc, sqlite3.OperationalError) and "database is locked" in str(exc):
                try:
                    await _handle_persistent_lock(run_id)
                except Exception as heal_exc:
                    logger.error("Milestone lock diagnosis failed for %s: %s", run_id, heal_exc)
            else:
                _milestone_lock_since.pop(run_id, None)
    return recovered


def _idempotent_run_type(*, screening_milestone: bool) -> str:
    """Keep an idempotent response in the durable run's API vocabulary."""
    return "milestone" if screening_milestone else "llm"


def _get_engine():
    if _engine is None:
        raise HTTPException(status_code=503, detail="Generator no inicializado")
    return _engine


def _get_storage():
    if _storage is None:
        raise HTTPException(status_code=503, detail="GeneratorStorage no inicializado")
    return _storage


def _reject_legacy_engine_or_400(use_nautilus: bool) -> None:
    """Fail loud (HTTP 400) when the retired legacy engine is requested.

    MUST be called at the top of every dispatch endpoint, BEFORE any DB write
    or run-state (`_current_run_id`) mutation.
    """
    if is_legacy_engine_requested(use_nautilus):
        raise HTTPException(status_code=400, detail=LEGACY_ENGINE_RETIRED_MSG)


# ── Estado del run actual ─────────────────────────────────────────────────────

_current_run_id: str | None = None   # run_id del task en curso (o None)
_current_task: asyncio.Task | None = None
_current_process: subprocess.Popen | None = None  # proceso worker Nautilus (AUTO/MANUAL/LLM comparten este slot; o None)
_llm_start_lock = asyncio.Lock()
_BATCH_POLL_SECONDS = 1.0
_recovered_batch_tasks: dict[str, asyncio.Task] = {}
_stopping_recovered_batches: set[str] = set()


def _terminate_recovered_batch(pid: int, created: int) -> bool:
    from backend.generator.process_identity import terminate_verified_process
    return terminate_verified_process(pid, created)


def _probe_batch_identity(pid: int, created: int) -> str:
    """Return alive/dead only on positive OS evidence; ambiguity stays unknown."""
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return 'dead' if ctypes.get_last_error() == 87 else 'unknown'
            try:
                started, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
                code = wintypes.DWORD()
                if not kernel.GetProcessTimes(handle, ctypes.byref(started), ctypes.byref(exited), ctypes.byref(kernel_time), ctypes.byref(user_time)) or not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return 'unknown'
                actual = (started.dwHighDateTime << 32) | started.dwLowDateTime
                return 'alive' if actual == created and code.value == 259 else 'dead'
            finally:
                kernel.CloseHandle(handle)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return 'dead'
        except (PermissionError, OSError):
            return 'unknown'
        data = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8')
        actual = int(data[data.rfind(')') + 2:].split()[19])
        return 'alive' if actual == created else 'dead'
    except (OSError, ValueError, IndexError, AttributeError, TypeError):
        return 'unknown'


def _batch_probe(row: dict) -> str:
    pid, created = row.get('worker_pid'), row.get('worker_created')
    if not isinstance(pid, int) or pid <= 0 or not isinstance(created, int):
        return 'legacy'
    return _probe_batch_identity(pid, created)


def _fresh_batch_heartbeat(row: dict) -> bool:
    try:
        heartbeat = datetime.fromisoformat(row.get('worker_heartbeat_at') or '')
        if heartbeat.tzinfo is None:
            return False
        return (datetime.now(timezone.utc) - heartbeat).total_seconds() < 60
    except (ValueError, TypeError, OverflowError):
        return False


def _stale_batch_heartbeat(row: dict) -> bool:
    try:
        heartbeat = datetime.fromisoformat(row.get('worker_heartbeat_at') or '')
        return heartbeat.tzinfo is not None and (datetime.now(timezone.utc) - heartbeat).total_seconds() >= 60
    except (ValueError, TypeError, OverflowError):
        return False


def _expired_unidentified_batch_lease(row: dict) -> bool:
    if row.get('status') != 'pending' or row.get('worker_pid') is not None or row.get('worker_heartbeat_at') is not None or not row.get('launch_nonce'):
        return False
    try:
        started = datetime.fromisoformat(row.get('launch_started_at') or '')
        return started.tzinfo is None or (datetime.now(timezone.utc) - started).total_seconds() >= _BATCH_LAUNCH_LEASE_SECONDS
    except (ValueError, TypeError, OverflowError):
        return True


async def _complete_batch_watch(storage, manager, run_id: str, run_type: str, ret: int | None = None) -> None:
    if manager is None:
        return
    if ret is not None and ret != 0:
        try:
            await storage.mark_run_stopped(run_id)
        except Exception:
            logger.exception('Could not mark batch %s stopped', run_id)
    detail = await storage.get_run_detail(run_id)
    if detail:
        progress = _run_detail_to_ws_progress(run_id, detail)
        progress['run_type'] = run_type
        manager.send_generator_progress(progress)


async def _watch_recovered_batch(storage, manager, run_id: str, run_type: str) -> None:
    try:
        while True:
            detail = await storage.get_batch_recovery_state(run_id)
            if detail is None:
                return
            if detail.get('status') in ('completed', 'stopped', 'error', 'failed', 'interrupted'):
                await _complete_batch_watch(storage, manager, run_id, run_type)
                return
            if run_id not in _stopping_recovered_batches and (_batch_probe(detail) == 'dead' or _expired_unidentified_batch_lease(detail)) and not _fresh_batch_heartbeat(detail):
                if await storage.interrupt_batch_if_unchanged(detail):
                    await _complete_batch_watch(storage, manager, run_id, run_type)
                    return
            await asyncio.sleep(_BATCH_POLL_SECONDS)
    finally:
        _recovered_batch_tasks.pop(run_id, None)


async def reconcile_batch_workers(*, attach: bool = False) -> list[dict]:
    storage = _get_storage()
    unresolved = []
    if await storage.get_running_batch_run() is None:
        return unresolved
    for row in await storage.list_running_batch_runs():
        if row['run_id'] == _current_run_id or row['run_id'] in _stopping_recovered_batches:
            unresolved.append(row)
            continue
        probe = _batch_probe(row)
        if (probe == 'dead' or _expired_unidentified_batch_lease(row)) and not _fresh_batch_heartbeat(row):
            if await storage.interrupt_batch_if_unchanged(row):
                continue
            row = await storage.get_run_detail(row['run_id'])
            if row is None or row.get('status') not in ('pending', 'in_progress', 'running', 'paused'):
                continue
        unresolved.append(row)
        if attach and (probe != 'legacy' or row.get('launch_nonce')) and row['run_id'] not in _recovered_batch_tasks:
            run_id = row['run_id']
            run_type = _run_detail_to_ws_progress(run_id, row)['run_type']
            task = asyncio.create_task(_watch_recovered_batch(storage, _ws_manager, run_id, run_type), name=f'recovered-batch-{run_id}')
            _recovered_batch_tasks[run_id] = task
    return unresolved


async def _guard_unresolved_classic(storage, *, allowed_run_id: str | None = None) -> None:
    """Guard the shared generator slot after reconciling classic workers."""
    from backend.generator.run_recovery import reconcile_classic
    if _current_run_id is None:
        batches = await reconcile_batch_workers()
        if batches:
            run_id = batches[0]['run_id']
            raise HTTPException(status_code=409, detail=f"Ya hay un run en curso: {run_id}. Usa POST /stop primero.")
    for run_id, liveness in await reconcile_classic(storage):
        if run_id != allowed_run_id:
            raise HTTPException(status_code=409, detail=f"Run LLM {run_id} no reconciliado (worker {liveness}); no se puede iniciar otro run.")


# ── Modelos Pydantic ──────────────────────────────────────────────────────────

def _validate_screening_mode_or_400(mode: str) -> None:
    from backend.generator.models import LLMRunConfig

    errors = LLMRunConfig(run_id="mode-check", backtest_mode=mode).validate()
    mode_errors = [error for error in errors if error.startswith("backtest_mode=")]
    if mode_errors:
        raise HTTPException(status_code=400, detail="; ".join(mode_errors))


class CombinatorConfigBody(BaseModel):
    modules: list[str] = ["orderflow", "depth", "general"]
    num_indicators: tuple[int, int] = (2, 3)
    direction: str = "LONG"
    timeframes: list[str] = ["5m", "15m"]
    allowed_market_modes: list[str] = ["TRENDING_BULLISH", "RANGE"]
    backtest_mode: str = "precise"
    sl_range: tuple[float, float] = (0.3, 0.8)
    sl_step: float = 0.1
    tp_type: str = "rr_ratio"
    tp1_range: tuple[float, float] = (1.0, 2.0)
    tp2_range: tuple[float, float] = (2.0, 3.5)
    max_hold_range: tuple[int, int] = (1200, 3600)
    trailing_enabled: bool = True
    trailing_type: str = "structure"
    max_strategies: int = 50
    # Position Sizing
    sizing_mode: str = "convergence"
    base_pct: float = 1.0
    per_extra_optional: float = 0.25
    max_pct: float = 2.5
    fixed_usd_amount: float = 250.0

    @field_validator("backtest_mode")
    @classmethod
    def _screening_mode(cls, value: str) -> str:
        return "precise" if value == "fast" else value


class ScreeningGatesBody(BaseModel):
    """Controles secundarios de actividad; no cambian BacktestConfig."""
    model_config = {"extra": "forbid"}
    min_trades_floor: int = Field(default=5, ge=0, strict=True)
    min_trades_per_day: float = Field(default=0.15, ge=0, allow_inf_nan=False)
    max_trades_per_day: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    min_active_bucket_pct: float = Field(default=0.30, ge=0, le=1, allow_inf_nan=False)
    prefilter_min_pf: float | None = Field(default=None, gt=0, le=1, allow_inf_nan=False)

    @model_serializer(mode="wrap")
    def _serialize_gates(self, handler):
        data = handler(self)
        if self.prefilter_min_pf is None:
            data.pop("prefilter_min_pf", None)
        return data


def _validate_activity_window(date_from: str, date_to: str, gates: ScreeningGatesBody, minimum: int) -> None:
    from datetime import date
    from backend.generator.screening_gates import ScreeningGateConfig, activity_trade_bounds

    try:
        days = (date.fromisoformat(date_to) - date.fromisoformat(date_from)).days + 1
    except ValueError:
        return  # existing date validation remains authoritative
    if days < 1:
        return
    config = ScreeningGateConfig(**gates.model_dump(exclude={"prefilter_min_pf"}), min_trades_override=minimum)
    low, high = activity_trade_bounds(days, config)
    if low > high:
        raise ValueError(f'activity minimum {low} exceeds maximum {high} for {days} days')


class _RunExecutionBody(BaseModel):
    execution: dict[str, Any] | None = None

    @field_validator("execution", mode="before")
    @classmethod
    def _normalize_execution(cls, raw: object) -> dict[str, Any] | None:
        return normalize_run_execution(raw)


class RunBody(_RunExecutionBody):
    mode: str = "auto"
    manual_yaml: str | None = None
    combinator: CombinatorConfigBody = CombinatorConfigBody()
    date_from: str = "2026-01-01"
    date_to: str = "2026-03-10"
    initial_capital: float = 500.0
    leverage: int = 5
    slippage_pct: float = 0.01
    taker_fee: float = 0.00055
    maker_fee: float = 0.00020
    min_profit_factor: float = 1.0
    max_drawdown_pct: float = 15.0
    min_trades: int = 10
    min_win_rate: float = 40.0
    max_consecutive_losses: int = 15
    min_avg_trade_pnl: float = 0.0
    min_avg_trade_pnl_enabled: bool = True
    screening_gates: ScreeningGatesBody = Field(default_factory=ScreeningGatesBody)
    max_stagnation_pct: float = 30.0
    seed: int | None = None
    shuffle: bool = True
    imbalance_warmup_days: int = 0
    use_nautilus: bool = True  # Default ON: Cribado (Nautilus screening) is the standard path

    @model_validator(mode="after")
    def _check_activity_window(self):
        if self.mode == "auto":
            _validate_activity_window(self.date_from, self.date_to, self.screening_gates, self.min_trades)
        elif self.execution:
            raise ValueError("execution is only supported for AUTO runs on this endpoint")
        return self


class RunManualBody(BaseModel):
    yaml_content: str
    combinator: CombinatorConfigBody = CombinatorConfigBody()
    date_from: str = "2026-01-01"
    date_to: str = "2026-03-10"
    initial_capital: float = 500.0
    leverage: int = 5
    slippage_pct: float = 0.01
    taker_fee: float = 0.00055
    maker_fee: float = 0.00020
    imbalance_warmup_days: int = 0
    use_nautilus: bool = True  # Default ON: Cribado (Nautilus screening) is the standard path


class ValidateYamlBody(BaseModel):
    yaml_content: str


class StopBody(BaseModel):
    run_id: str
    force: bool = False


class SaveBody(BaseModel):
    pass   # sin body extra; usa el strategies_dir del engine


class PromoteFreshBody(BaseModel):
    """Body for recording SCREENING→VALIDATED promotion lineage (PR3).
    nautilus_run_id is the fresh replay run (cache_mode=none) launched from the
    Generator UI against the same strategy YAML + dates. The mark endpoint
    injects the link into the screening strategy's fitness_json.
    """
    nautilus_run_id: str


# ── Modelos Pydantic — LLM runs ───────────────────────────────────────────────

def _default_llm_exit_constraints() -> dict[str, Any]:
    """Defaults permisivos para exploración LLM scalping/intradía."""
    return {
        "sl_range": [0.3, 1.5],
        "tp1_range": [2.0, 3.5],
        "tp2_range": [3.0, 5.0],
        "trailing_types": ["breakeven"],
        "max_hold_range": [7200, 28800],
        "tp1_close_range": [100.0, 100.0],
        "exit_on_exhaustion": "deny",
        "context_invalidation": "deny",
    }

class _StrictLLMBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompositionBody(_StrictLLMBody):
    required_modules: list[str] = Field(default_factory=list)
    required_indicator_patterns: list[str] = Field(default_factory=list)
    forbidden_indicator_patterns: list[str] = Field(default_factory=list)

    @field_validator("required_modules", "required_indicator_patterns", "forbidden_indicator_patterns")
    @classmethod
    def _validate_list(cls, values, info):
        values = [value.strip() for value in values]
        if any(not value for value in values):
            raise ValueError(f"composition.{info.field_name} no admite valores vacíos")
        if len(set(values)) != len(values):
            raise ValueError(f"composition.{info.field_name} no admite duplicados")
        if info.field_name == "required_modules":
            from backend.generator.strategy_intent import IndicatorModule
            if set(values) - {item.value for item in IndicatorModule}:
                raise ValueError("composition.required_modules contiene módulos desconocidos")
        return values

    @model_validator(mode="after")
    def _check_overlap(self):
        if set(self.required_indicator_patterns) & set(self.forbidden_indicator_patterns):
            raise ValueError("composition.forbidden_indicator_patterns contiene patrones también requeridos")
        return self


class LLMRunConfigBody(_StrictLLMBody, _RunExecutionBody):
    """Configuración del run LLM (qué backtest hacer, qué datos usar)."""
    direction: str = "BOTH"
    trigger_timeframes: list[str] = ["5m", "15m", "1h"]
    context_timeframes: list[str] = ["4h", "1D"]
    backtest_mode: str = "precise"
    date_from: str = "2026-01-01"
    date_to: str = "2026-03-10"
    max_iterations: int = 25
    initial_capital: float = 1000.0
    leverage: int = 1
    sizing_mode: str = "fixed_usd"
    sizing_params: dict = {}
    exit_constraints: dict = Field(default_factory=_default_llm_exit_constraints)
    fitness_targets: dict = {}
    screening_gates: ScreeningGatesBody = Field(default_factory=ScreeningGatesBody)
    indicator_filters: dict = {}
    composition: CompositionBody | None = None
    slippage_pct: float = 0.01
    taker_fee: float = 0.00055
    maker_fee: float = 0.00020
    imbalance_warmup_days: int = 0
    label: str = ""
    source: str = "web"
    use_memory: bool = False
    memory_top_n: int = 5
    memory_mode: str = "off"  # "off" | "winners" | "lessons" | "both"
    enabled_archetypes: list[str] | None = None

    @field_validator("backtest_mode")
    @classmethod
    def _screening_mode(cls, value: str) -> str:
        return "precise" if value == "fast" else value

    @model_validator(mode="after")
    def _check_activity_window(self):
        from backend.backtest.indicator_availability import merge_generator_family_exclusions
        merge_generator_family_exclusions({}, self.indicator_filters)
        modules = self.indicator_filters.get("modules")
        if self.composition is not None and modules and set(self.composition.required_modules) - set(modules):
            raise ValueError("composition.required_modules debe estar incluido en indicator_filters.modules")
        _validate_activity_window(self.date_from, self.date_to, self.screening_gates,
                                  int(self.fitness_targets.get("min_trades", 10)))
        return self


class LLMDesignerConfigBody(_StrictLLMBody):
    """Parámetros del loop autónomo del LLM Designer."""
    provider: str = "opencode_zen"
    provider_fallback: Literal["openai", "none"] = "openai"
    model: str | None = None
    temperature: float = 0.7
    temperature_override: bool = False
    max_tokens: int = 8192
    response_format: str = "yaml_strategy"
    target_passed: int = 1
    # Presupuesto del run elegido por el operador: finito y > 0, sin techo global.
    max_budget_usd: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    # Nombres de UI → mapean a DesignerConfig.max_failures y .patience
    max_consecutive_failures: int = 12
    no_improvement_patience: int = 10
    dry_run: bool = False
    context_window_budget: float = 0.85
    max_context_turns: int = 6
    planner_mode: Literal["off", "separate", "embedded"] = "off"
    critic_mode: Literal["deterministic", "llm"] = "deterministic"

    @model_validator(mode="after")
    def resolve_zen_model(self) -> "LLMDesignerConfigBody":
        if self.provider == "opencode_zen" and not self.model:
            from backend.llm.catalog import get_provider_info

            self.model = get_provider_info("opencode_zen").default_model
        return self


class LLMRunBody(_StrictLLMBody):
    """Body completo para iniciar un run LLM autónomo."""
    strategy_brief: str = Field(min_length=1, max_length=STRATEGY_BRIEF_MAX_LENGTH)
    run_config: LLMRunConfigBody = Field(default_factory=LLMRunConfigBody)
    designer: LLMDesignerConfigBody = Field(default_factory=LLMDesignerConfigBody)
    use_nautilus: bool = True  # Default ON: Cribado (Nautilus screening) is the standard path
    strategy_request: StrategyRequest | None = None
    generator_features: dict[str, bool] | None = None
    _legacy_request: StrategyRequest | None = PrivateAttr(default=None)

    @field_validator("generator_features", mode="before")
    @classmethod
    def _validate_generator_features(cls, value: Any) -> Any:
        if isinstance(value, dict):
            from backend.generator.features import GeneratorFeatures
            GeneratorFeatures.from_mapping(value)
        return value

    @model_validator(mode="before")
    @classmethod
    def _lift_structured_strategy_brief(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        request = payload.get("strategy_request")
        request_brief = (
            request.strategy_brief
            if isinstance(request, StrategyRequest)
            else request.get("strategy_brief") if isinstance(request, dict) else None
        )
        if "strategy_brief" not in payload and request_brief is not None:
            payload["strategy_brief"] = request_brief
        elif request_brief is not None and str(payload.get("strategy_brief", "")).strip() != str(request_brief).strip():
            raise ValueError("strategy_brief must match strategy_request.strategy_brief")
        return payload

    @model_validator(mode="after")
    def _normalize_request_mode(self) -> "LLMRunBody":
        features = self.generator_features or {}
        if self.designer.planner_mode == 'separate' and not features.get('hypothesis_planner_v1', False):
            raise ValueError("planner_mode='separate' requires generator_features.hypothesis_planner_v1=true")
        # Embedded: la ficha viaja en la misma respuesta tipada que el draft (M2.6).
        if self.designer.planner_mode == 'embedded' and not (
                features.get('hypothesis_planner_v1', False) and features.get('structured_strategy_draft_v1', False)):
            raise ValueError("planner_mode='embedded' requires generator_features.hypothesis_planner_v1=true "
                             "and structured_strategy_draft_v1=true")
        # Crítico LLM consultivo (M6.3): sólo sobre el crítico determinístico activo.
        if self.designer.critic_mode == 'llm' and not features.get('hypothesis_critic_v1', False):
            raise ValueError("critic_mode='llm' requires generator_features.hypothesis_critic_v1=true")
        if self.designer.critic_mode == 'llm':
            from backend.generator.llm_designer.llm_critic import SUPPORTED_PROVIDERS

            if self.designer.provider not in SUPPORTED_PROVIDERS:
                raise ValueError("critic_mode='llm' requires a direct OpenAI or Anthropic provider")
        request = self.strategy_request
        if request is not None and request.execution_constraints.backtest_mode == "fast":
            self._legacy_request = request
            constraints = request.execution_constraints.model_copy(update={"backtest_mode": "precise"})
            self.strategy_request = request.model_copy(update={"execution_constraints": constraints})
        return self

    @field_validator("strategy_brief")
    @classmethod
    def _normalize_strategy_brief(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("strategy_brief must contain non-whitespace text")
        return normalized


MILESTONE_PROMPT_FEATURE = "system_prompt_v2_v1"


class MilestoneRunBody(_StrictLLMBody):
    """Server-owned admission body for the bounded screening milestone."""

    strategy_brief: str = Field(min_length=1, max_length=STRATEGY_BRIEF_MAX_LENGTH)
    run_config: LLMRunConfigBody = Field(default_factory=LLMRunConfigBody)
    designer: LLMDesignerConfigBody = Field(default_factory=LLMDesignerConfigBody)
    use_nautilus: Literal[True] = True
    # Only the v2 system prompt (the A/B winner, docs/generator_evals/AB_RESULTS_SUMMARY.md)
    # applies to the milestone lane; every other generator feature stays classic-only.
    generator_features: dict[str, bool] | None = None

    @field_validator("generator_features", mode="before")
    @classmethod
    def _only_prompt_v2(cls, value: Any) -> Any:
        if value is None:
            return value
        if not isinstance(value, dict):
            raise ValueError("generator_features must be an object")
        from backend.generator.features import GeneratorFeatures
        GeneratorFeatures.from_mapping(value)
        extra = sorted(set(value) - {MILESTONE_PROMPT_FEATURE})
        if extra:
            raise ValueError(f"{', '.join(extra)}: classic flow only (milestone accepts {MILESTONE_PROMPT_FEATURE})")
        return value

    @field_validator("strategy_brief")
    @classmethod
    def _require_instruction(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("strategy_brief must contain non-whitespace text")
        return value

    @model_validator(mode="after")
    def _require_productive_screening(self) -> "MilestoneRunBody":
        if self.designer.planner_mode in ('separate', 'embedded'):
            raise ValueError(f"planner_mode='{self.designer.planner_mode}' requires generator_features (classic flow only)")
        if self.designer.critic_mode == 'llm':
            raise ValueError("critic_mode='llm' requires generator_features (classic flow only)")
        if self.designer.dry_run:
            raise ValueError("dry_run cannot produce screening evidence")
        return self


def _build_milestone_request(
    body: MilestoneRunBody, run_id: str
) -> tuple[StrategyRequest, Any]:
    """Assemble the authoritative request without trusting client interpretation."""

    from backend.generator.request_assembler import assemble_strategy_request

    run_config = _build_llm_run_config(body, run_id)
    request = assemble_strategy_request(
        run_id=run_id,
        strategy_brief=body.strategy_brief,
        run_config=run_config,
    )
    return request, run_config


class LLMStopBody(BaseModel):
    run_id: str


# ── Helper: convertir Pydantic → GeneratorConfig ──────────────────────────────

def _body_to_generator_config(body: RunBody):
    """Convierte el Pydantic body a un GeneratorConfig dataclass."""
    from backend.generator.models import CombinatorConfig, GeneratorConfig

    combinator = CombinatorConfig(
        modules=body.combinator.modules,
        num_indicators=tuple(body.combinator.num_indicators),
        direction=body.combinator.direction,
        timeframes=body.combinator.timeframes,
        allowed_market_modes=body.combinator.allowed_market_modes,
        backtest_mode=body.combinator.backtest_mode,
        sl_range=tuple(body.combinator.sl_range),
        sl_step=body.combinator.sl_step,
        tp_type=body.combinator.tp_type,
        tp1_range=tuple(body.combinator.tp1_range),
        tp2_range=tuple(body.combinator.tp2_range),
        max_hold_range=tuple(body.combinator.max_hold_range),
        trailing_enabled=body.combinator.trailing_enabled,
        trailing_type=body.combinator.trailing_type,
        max_strategies=body.combinator.max_strategies,
        sizing_mode=body.combinator.sizing_mode,
        base_pct=body.combinator.base_pct,
        per_extra_optional=body.combinator.per_extra_optional,
        max_pct=body.combinator.max_pct,
        fixed_usd_amount=body.combinator.fixed_usd_amount,
    )
    return GeneratorConfig(
        mode=body.mode,
        manual_yaml=body.manual_yaml,
        combinator=combinator,
        date_from=body.date_from,
        date_to=body.date_to,
        initial_capital=body.initial_capital,
        leverage=body.leverage,
        slippage_pct=body.slippage_pct,
        taker_fee=body.taker_fee,
        maker_fee=body.maker_fee,
        min_profit_factor=body.min_profit_factor,
        max_drawdown_pct=body.max_drawdown_pct,
        min_trades=body.min_trades,
        min_win_rate=body.min_win_rate,
        max_consecutive_losses=body.max_consecutive_losses,
        min_avg_trade_pnl=body.min_avg_trade_pnl,
        max_stagnation_pct=body.max_stagnation_pct,
        seed=body.seed,
        shuffle=body.shuffle,
    )


def _build_llm_run_config(body: LLMRunBody, run_id: str):
    """Convierte LLMRunBody → LLMRunConfig dataclass."""
    from backend.generator.models import LLMRunConfig

    rc = body.run_config
    return LLMRunConfig(
        run_id=run_id,
        run_type="llm",
        source=rc.source,
        strategy_brief=body.strategy_brief,
        direction=rc.direction,
        trigger_timeframes=list(rc.trigger_timeframes),
        context_timeframes=list(rc.context_timeframes),
        backtest_mode=rc.backtest_mode,
        date_from=rc.date_from,
        date_to=rc.date_to,
        max_iterations=rc.max_iterations,
        initial_capital=rc.initial_capital,
        leverage=rc.leverage,
        sizing_mode=rc.sizing_mode,
        sizing_params=dict(rc.sizing_params),
        exit_constraints=dict(rc.exit_constraints),
        fitness_targets=dict(rc.fitness_targets),
        screening_gates=rc.screening_gates.model_dump(exclude_unset=True, exclude_none=True),
        execution=rc.execution,
        indicator_filters={'modules': ['general', 'orderflow', 'technical'], **dict(rc.indicator_filters)},
        composition=rc.composition.model_dump() if rc.composition is not None else None,
        slippage_pct=rc.slippage_pct,
        taker_fee=rc.taker_fee,
        maker_fee=rc.maker_fee,
        imbalance_warmup_days=rc.imbalance_warmup_days,
        label=rc.label,
        use_memory=rc.use_memory,
        memory_top_n=rc.memory_top_n,
        memory_mode=rc.memory_mode,
        enabled_archetypes=list(rc.enabled_archetypes) if rc.enabled_archetypes else None,
    )


def _build_designer_config(body: LLMRunBody):
    """Convierte LLMDesignerConfigBody → DesignerConfig dataclass.

    Mapeo de nombres de UI → nombres reales del dataclass:
      max_consecutive_failures → max_failures
      no_improvement_patience  → patience
      enforce_diversity        → NO existe, ignorar
    """
    from backend.generator.llm_designer.models import DesignerConfig
    from backend.generator.features import GeneratorFeatures

    d = body.designer
    return DesignerConfig(
        provider=d.provider,
        provider_fallback=d.provider_fallback,
        model=d.model,
        temperature=d.temperature,
        temperature_override=d.temperature_override,
        max_tokens=d.max_tokens,
        response_format=d.response_format,
        target_passed=d.target_passed,
        max_budget_usd=d.max_budget_usd,
        max_failures=d.max_consecutive_failures,
        patience=d.no_improvement_patience,
        dry_run=d.dry_run,
        context_window_budget=d.context_window_budget,
        max_context_turns=d.max_context_turns,
        features=GeneratorFeatures.from_mapping(getattr(body, 'generator_features', None) or {}),
        planner_mode=d.planner_mode,
        critic_mode=d.critic_mode,
    )


def _manual_body_to_generator_config(body: RunManualBody):
    """Convierte RunManualBody → GeneratorConfig en modo manual."""
    run_body = RunBody(
        mode="manual",
        manual_yaml=body.yaml_content,
        combinator=body.combinator,
        date_from=body.date_from,
        date_to=body.date_to,
        initial_capital=body.initial_capital,
        leverage=body.leverage,
        slippage_pct=body.slippage_pct,
        taker_fee=body.taker_fee,
        maker_fee=body.maker_fee,
        # Filtros permisivos para manual
        min_profit_factor=0.0,
        max_drawdown_pct=100.0,
        min_trades=0,
        min_win_rate=0.0,
        max_consecutive_losses=9999,
        min_avg_trade_pnl=-9999.0,
        max_stagnation_pct=100.0,
    )
    return _body_to_generator_config(run_body)


# M-1: familias de indicadores DATA-DEPENDENT — no son always-dead (funcionan CON
# su parquet), pero publican None si la data no está provista. Mapeo prefijo→dir.
_DATA_DEPENDENT_FAMILIES: dict[str, str] = {
    "net_": "net_positions",
    "liq_": "liquidations",
    "oi_": "oi_history",
}


def _warn_data_dependent_unprovisioned(yaml_content: str) -> list[str]:
    """Best-effort: detecta keys net_/liq_/oi_ cuya data no está en disco y avisa.

    NO bloquea (esas keys son válidas con data; el owner puede estar re-descargando)
    — solo loguea para que un run que las use sin data no aparezca signal-dead en
    silencio. Devuelve la lista de familias sin data provista.
    """
    try:
        # Parsear y mirar los NOMBRES de indicadores (no substring crudo del texto):
        # un raw `"oi_" in yaml` daba falso-positivo con keys poi_* (poi_buy_count) y
        # con descripciones. Se chequea el prefijo contra el nombre del indicador.
        _yd = yaml.safe_load(yaml_content) or {}
        _names: list[str] = []
        if isinstance(_yd, dict):
            _blocks = list(_yd.get("required_conditions") or [])
            _opt = _yd.get("optional_conditions") or {}
            if isinstance(_opt, dict):
                _blocks += list(_opt.get("conditions") or [])
            _blocks += list(_yd.get("exit_conditions") or [])
            for _b in _blocks:
                if isinstance(_b, dict):
                    _ind = str(_b.get("indicator", "")).strip().lower()
                    if _ind:
                        _names.append(_ind)
        referenced = [
            pfx for pfx in _DATA_DEPENDENT_FAMILIES
            if any(n.startswith(pfx) for n in _names)
        ]
        if not referenced:
            return []
        from pathlib import Path
        base = _rtb_data_dir() / "btcusdt"
        missing: list[str] = []
        for pfx in referenced:
            d = base / _DATA_DEPENDENT_FAMILIES[pfx]
            has_data = d.is_dir() and any(d.glob("*.parquet"))
            if not has_data:
                missing.append(pfx.rstrip("_"))
        if missing:
            logger.warning(
                "Estrategia referencia familias data-dependent %s pero su data no "
                "está provista (data/btcusdt/{net_positions,liquidations,oi_history} "
                "vacío) — esas condiciones publicarán None en Cribado (signal-dead "
                "hasta descargar la data). No bloquea.", missing,
            )
        return missing
    except Exception as exc:  # nunca romper el request por el chequeo de data
        logger.debug("chequeo data-dependent falló (no fatal): %s", exc)
        return []


def _reject_duplicate_evaluation_or_400(yaml_content: str, yaml_dict: Any, *, source: str = "manual") -> None:
    """S29/S38: reject evaluation duplicates/merges and unsupported intrabar comparisons."""
    from backend_nautilus.signals.strategy_loader import reject_duplicate_evaluation_keys
    from backend_nautilus.signals.strategy_validator import (
        StrategyValidationError,
        validate_raw_intrabar_comparison_support,
    )

    try:
        reject_duplicate_evaluation_keys(yaml_content, yaml_dict, source=source)
        validate_raw_intrabar_comparison_support(yaml_dict)
    except StrategyValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _validate_manual_yaml_or_raise(yaml_content: str) -> dict[str, Any]:
    """Valida el YAML manual contra el catálogo antes de lanzar el backtest."""
    try:
        yaml_dict = yaml.safe_load(yaml_content)
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=400, detail=f"YAML inválido: {exc}") from exc

    if not isinstance(yaml_dict, dict):
        raise HTTPException(
            status_code=400,
            detail="El YAML manual debe representar una sola estrategia (dict raíz).",
        )

    _reject_duplicate_evaluation_or_400(yaml_content, yaml_dict)

    if "evaluation" in yaml_dict:
        from backend_nautilus.signals.strategy_loader import parse_evaluation_config
        from backend_nautilus.signals.strategy_validator import StrategyValidationError

        strategy_label = str(yaml_dict.get("name") or "manual")
        try:
            evaluation_cfg = parse_evaluation_config(
                yaml_dict["evaluation"], strategy_label,
            )
        except StrategyValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        mode = getattr(evaluation_cfg, "mode", "bar_close")
        if mode in ("interval", "on_change"):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"evaluation.mode={mode} no se puede correr en Cribado "
                    f"para la estrategia '{strategy_label}': requiere un fresh "
                    "Replay Nautilus (screening approximate no soporta "
                    "evaluación intrabar)."
                ),
            )

    catalog = load_semantic_catalog()
    errors = validate_strategy_dict_with_catalog(
        yaml_dict,
        allowed_names=set(catalog.keys()),
        catalog=catalog,
    )
    if errors:
        raise HTTPException(status_code=400, detail="; ".join(errors))

    # NOTA (JD R2): R01-R08 se SURFACEAN pero NO bloquean el path humano/manual.
    # Un hard-block acá rechazaba las propias estrategias committeadas del repo
    # (ej. sweep_continuation_long.yaml mezcla sweep_detected+aggressive_burst_detected,
    # ambos triggers → R01/R02) que son válidas y funcionales: R01-R08 son guardrails
    # PARA EL LLM, no leyes universales. El humano decide. Las issues se exponen en
    # la respuesta de /validate-yaml (semantic_issues) y se loguean acá — no silencioso.
    try:
        _sem = validate_strategy_semantics(yaml_dict, catalog=catalog)
        if _sem is not None and not _sem.is_valid:
            _errs = [f"{i.rule_id}: {i.message}" for i in _sem.issues
                     if getattr(i.severity, "value", str(i.severity)) == "ERROR"]
            logger.info(
                "YAML manual con issues semánticas R01-R08 (no bloqueante, humano decide): %s",
                _errs,
            )
    except Exception as _sem_exc:  # una falla del validador no debe romper el request
        logger.warning("validación semántica manual falló (no fatal): %s", _sem_exc)

    # Nautilus Cribado gate — shared by /validate-yaml AND /run-manual so BOTH
    # reject unsupported-indicator strategies identically (before this, /validate
    # -yaml had NO gate at all — a strategy that would die in Cribado validated OK).
    # NEVER silently fall back to Legacy.
    _unsupported = find_unsupported_nautilus_indicators(yaml_content)
    if _unsupported:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "NAUTILUS_UNSUPPORTED_INDICATORS",
                "message": build_unsupported_error_message(_unsupported),
                "unsupported_indicators": _unsupported,
                "result_class": "SCREENING",
                "no_fallback": True,
                "fix": "Remove the unsupported depth/dead conditions from the strategy.",
            },
        )

    # M-1: aviso no-bloqueante si referencia net_/liq_/oi_ sin data provista.
    _warn_data_dependent_unprovisioned(yaml_content)

    return yaml_dict


def _get_nautilus_venv_python() -> str:
    """Resolve the .venv-nautilus Python executable from NAUTILUS_VENV_PATH.

    Raises HTTPException(400) with a clear message if not configured or the
    executable does not exist on disk.  NEVER falls back to sys.executable —
    venv isolation from backend_nautilus is mandatory.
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
            detail=f"Nautilus engine unavailable: NAUTILUS_VENV_PATH executable not found: {venv_path}",
        )
    return venv_path


def _resolve_llm_logs_root() -> str:
    """Honor the isolated runtime log root when a generator worker is hosted."""
    return os.environ.get("RTB_LLM_LOGS_ROOT", os.path.join(os.getcwd(), "logs"))


def _launch_nautilus_worker(
    venv_python: str, run_id: str, db_path: str, launch_nonce: str
) -> tuple[subprocess.Popen, str]:
    """Spawn nautilus_batch_worker subprocess, return (proc, log_path).

    Raises HTTPException(500) if Popen fails.
    """
    cmd = [
        venv_python, "-m", "backend_nautilus.generator.nautilus_batch_worker",
        run_id, "--db-path", db_path, "--cache-dir", str(_nautilus_cache_dir()),
        "--launch-nonce", launch_nonce,
    ]
    logs_dir = _resolve_llm_logs_root()
    os.makedirs(logs_dir, exist_ok=True)
    log_path = os.path.join(logs_dir, f"nautilus_worker_{run_id}.log")
    try:
        fh = open(log_path, "w", encoding="utf-8", buffering=1)
    except OSError:
        fh = None
    try:
        proc = subprocess.Popen(
            cmd, cwd=os.getcwd(),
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
        raise HTTPException(status_code=500, detail=f"Error launching Nautilus worker: {exc}")
    return proc, log_path


def _partition_screenable_strategies(strategies: list, catalog=None) -> tuple[list, int, list[str], int]:
    """Split AUTO strategies into Cribado-screenable and dropped ones.

    Returns (kept, dropped_count, unsupported "module.indicator" names, semantic
    violations among kept). Unserializable strategies are dropped fail-closed;
    R01-R08 violations are counted, never dropped (combinator-curated).
    """
    kept: list = []
    dropped = 0
    sem_violations = 0
    unsupported: set[str] = set()
    for strategy in strategies:
        try:
            yaml_txt = yaml.dump(strategy, allow_unicode=True, default_flow_style=False)
        except Exception:
            dropped += 1
            continue
        bad = find_unsupported_nautilus_indicators(yaml_txt)
        if bad:
            dropped += 1
            unsupported.update(bad)
            continue
        if catalog is not None:
            try:
                if not validate_strategy_semantics(strategy, catalog=catalog).is_valid:
                    sem_violations += 1
            except Exception as exc:
                logger.warning("AUTO: validación semántica de una estrategia falló (no fatal): %s", exc)
        kept.append(strategy)
    return kept, dropped, sorted(unsupported), sem_violations


_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _rtb_data_dir() -> Path:
    """Data root: explicit RTB_DATA_DIR verbatim, else <project>/data (CWD-independent)."""
    override = os.environ.get("RTB_DATA_DIR")
    return Path(override) if override else _PROJECT_ROOT / "data"


def _nautilus_cache_dir() -> Path:
    """Cribado cache dir: explicit NAUTILUS_CACHE_DIR verbatim, else under the project data root."""
    override = os.environ.get("NAUTILUS_CACHE_DIR")
    return Path(override) if override else _PROJECT_ROOT / "data" / "nautilus_indicator_cache" / "btcusdt_precise"


def _ensure_nautilus_cache_coverage_or_400(
    date_from: str,
    date_to: str,
    *,
    imbalance_warmup_days: int = 0,
) -> None:
    """Pre-flight: verify Nautilus-native cache covers the full date range.

    Raises HTTPException(400) with ``missing_dates`` and ``build_command``
    when ANY day in [date_from, date_to] is uncovered or stale.

    This runs BEFORE any DB write or subprocess spawn — the operator sees the
    actionable error immediately and the DB stays clean.
    """
    try:
        from backend_nautilus.backtest.cache import (
            check_nautilus_cache_coverage,
            CacheContractError,
        )
    except ImportError:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "NAUTILUS_ENGINE_UNAVAILABLE",
                "message": (
                    "Nautilus engine (backend_nautilus) is not installed or not importable. "
                    "Set NAUTILUS_VENV_PATH in .env or install backend_nautilus to use Nautilus screening."
                ),
                "result_class": "SCREENING",
                "no_fallback": True,
            },
        )

    from pathlib import Path
    from datetime import date as _dt_date

    # Validate date range — date_from must be <= date_to
    try:
        _start = _dt_date.fromisoformat(date_from)
        _end = _dt_date.fromisoformat(date_to)
        if _start > _end:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "INVALID_DATE_RANGE",
                    "message": f"date_from ({date_from}) must be <= date_to ({date_to}).",
                    "result_class": "SCREENING",
                    "no_fallback": True,
                },
            )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "INVALID_DATE_FORMAT",
                "message": f"Invalid date format: {exc}. Use YYYY-MM-DD.",
                "result_class": "SCREENING",
                "no_fallback": True,
            },
        )

    cache_dir = _nautilus_cache_dir()

    try:
        report = check_nautilus_cache_coverage(
            date_from=date_from,
            date_to=date_to,
            symbol="btcusdt",
            cache_dir=cache_dir,
            imbalance_warmup_enabled=imbalance_warmup_days > 0,
            imbalance_warmup_lookback_days=imbalance_warmup_days,
        )
    except CacheContractError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "NAUTILUS_CACHE_CONTRACT_ERROR",
                "message": str(exc),
                "result_class": "SCREENING",
                "no_fallback": True,
            },
        )

    if report.uncovered_dates:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "NAUTILUS_CACHE_COVERAGE_INCOMPLETE",
                "message": "Nautilus-native cache is required for Generator SCREENING runs.",
                "result_class": "SCREENING",
                "cache_mode": "nautilus_native",
                "cache_source": "nautilus_native",
                "date_from": date_from,
                "date_to": date_to,
                "missing_dates": report.uncovered_dates,
                "build_command": report.build_command,
                "no_fallback": True,
            },
        )


@router.post("/validate-yaml")
async def validate_manual_yaml(body: ValidateYamlBody) -> dict[str, Any]:
    """Valida un YAML manual con las mismas reglas que /run-manual.

    Hard errors (catálogo desconocido, indicadores no soportados por Cribado)
    ya se rechazan dentro de `_validate_manual_yaml_or_raise` (400/422). Las
    reglas semánticas R01-R08 se SURFACEAN como advertencias no bloqueantes: un
    YAML escrito a mano puede violar una regla a propósito (el humano decide),
    pero antes se dropeaban en silencio — ahora se reportan.
    """
    yaml_dict = _validate_manual_yaml_or_raise(body.yaml_content)

    semantic_issues: list[dict[str, Any]] = []
    try:
        _sem = validate_strategy_semantics(yaml_dict, catalog=load_semantic_catalog())
        semantic_issues = [
            {
                "rule_id": i.rule_id,
                "severity": i.severity.value if hasattr(i.severity, "value") else str(i.severity),
                "message": i.message,
                "indicators": list(i.offending_indicators or []),
            }
            for i in _sem.issues
        ]
    except Exception as exc:  # nunca romper la validación por un fallo semántico
        logger.warning("validate-yaml: validación semántica falló (no fatal): %s", exc)

    # L-2: surfacear el aviso data-dependent (net_/liq_/oi_ sin parquet) en la
    # respuesta HTTP, no solo en el log — no-bloqueante (esas keys son válidas con
    # data; el operador ve el caveat en vez de un 'valid: true' sin contexto).
    data_dependent_missing = _warn_data_dependent_unprovisioned(body.yaml_content)

    return {
        "valid": True,
        "strategy_name": yaml_dict.get("name"),
        "message": "OK — YAML valido para run manual",
        "semantic_issues": semantic_issues,
        "data_dependent_missing": data_dependent_missing,
    }


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/run")
async def start_run(body: RunBody) -> dict:
    async with _llm_start_lock:
        await _guard_unresolved_classic(_get_storage())
        return await _start_run_locked(body)


async def _start_run_locked(body: RunBody) -> dict:
    """Inicia el generador en background (auto mode).

    Retorna inmediatamente. Progreso via WebSocket type='generator_progress'.
    """
    global _current_run_id, _current_task, _current_process

    if _current_run_id is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Ya hay un run en curso: {_current_run_id}. Usa POST /stop primero.",
        )

    _reject_legacy_engine_or_400(body.use_nautilus)
    if body.combinator.backtest_mode == "full":
        _validate_screening_mode_or_400(body.combinator.backtest_mode)

    engine = _get_engine()
    config = _body_to_generator_config(body)

    # Resolve Nautilus venv BEFORE any run state is set — raises HTTP 400 if missing.
    # NEVER falls back to sys.executable; venv isolation from backend_nautilus is mandatory.
    venv_python = _get_nautilus_venv_python()
    _ensure_nautilus_cache_coverage_or_400(
        body.date_from,
        body.date_to,
        imbalance_warmup_days=body.imbalance_warmup_days,
    )

    if config.mode == "manual":
        _validate_manual_yaml_or_raise(config.manual_yaml or "")

    # Generar run_id anticipado (el engine lo genera internamente también, se sobreescribe)
    import time
    anticipated_run_id = f"gen_{time.time_ns()}"
    _current_run_id = anticipated_run_id

    # Calcular total de estrategias para info inmediata
    try:
        if config.mode == "auto":
            strategies = engine.combinator.generate_auto(config.combinator)
            if body.execution:
                strategies = [apply_run_execution(candidate, body.execution) for candidate in strategies]
        else:
            strategies = engine.combinator.generate_manual(config.manual_yaml or "")
        total = len(strategies)
    except ValueError as exc:
        logger.warning("Configuración inválida: %s", exc)
        _current_run_id = None
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Error inesperado en generate_auto: %s", exc)
        _current_run_id = None
        raise HTTPException(status_code=500, detail=str(exc))

    # G1: apply the SAME validation frontier the LLM/manual paths use to AUTO
    # combinator output. Previously combinator strategies were dispatched with NO
    # Cribado gate and NO R01-R08 — the depth-family force-include (combinator's
    # available_in bypass) injected unported-depth strategies straight into
    # Cribado, wasting screening compute on permanently-dead conditions.
    #   - Cribado gate → DROP (unsupported indicators can never screen).
    #   - Semantic R01-R08 → LOG only (JD R2): el combinator genera por diseño
    #     estrategias que violan reglas heurísticas (single required non-fast-horizon
    #     → R03; prerequisitos trigger → R01) pero son funcionales. Dropearlas vacía
    #     familias enteras (sweep, breakouts largos). R01-R08 son guardrails del LLM,
    #     no leyes del combinator curado — se loguean, no se dropean.
    _auto_sem_violations = 0  # expuesto en la respuesta (F2: no solo en logs)
    if config.mode == "auto" and strategies:
        _kept, _dropped_gate, _unsupported_names, _sem_violations = (
            _partition_screenable_strategies(strategies, catalog=load_semantic_catalog())
        )
        if _dropped_gate or _sem_violations:
            logger.warning(
                "AUTO run %s: %d dropped by Cribado gate (unsupported indicators); "
                "%d kept strategies have semantic R01-R08 violations (logged, not "
                "dropped — combinator-curated). Total generated=%d, dispatched=%d.",
                anticipated_run_id, _dropped_gate, _sem_violations, total, len(_kept),
            )
        _auto_sem_violations = _sem_violations
        strategies = _kept
        total = len(strategies)
        if not strategies:
            _current_run_id = None
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "NO_SCREENABLE_STRATEGIES",
                    "message": (
                        "Every generated strategy referenced indicators unsupported "
                        "by Nautilus Cribado (all dropped by the gate). Adjust the "
                        "combinator modules/indicators."
                        + (f" Rejected: {', '.join(_unsupported_names[:20])}." if _unsupported_names else "")
                    ),
                    # S15: name the rejecting indicators, not only the outcome.
                    "unsupported_indicators": _unsupported_names[:50],
                    "result_class": "SCREENING",
                    "no_fallback": True,
                },
            )

    # ── Nautilus dispatch (legacy engine retired — always Nautilus, see engine_policy.py) ──
    import dataclasses as _dc
    run_id = anticipated_run_id
    config_dict = {
        "mode": "auto",
        "launch_mode": config.mode,
        **({"execution": body.execution} if body.execution and config.mode == "auto" else {}),
        "date_from": body.date_from,
        "date_to": body.date_to,
        "initial_capital": body.initial_capital,
        "leverage": body.leverage,
        "slippage_pct": body.slippage_pct,
        "taker_fee": body.taker_fee,
        # Nautilus worker reads fees_pct as PERCENT (0.055 = 0.00055 fraction);
        # stage taker_fee * 100 so non-default fees reach the worker.
        "fees_pct": body.taker_fee * 100,
        "maker_fee": body.maker_fee,
        "imbalance_warmup_days": body.imbalance_warmup_days,
        "combinator": _dc.asdict(config.combinator),
        # Operator fitness filters — forwarded to the Nautilus worker so Cribado
        # screening applies the SAME thresholds as the legacy engine (the worker
        # reads these top-level keys; without them it silently used defaults).
        "min_profit_factor": body.min_profit_factor,
        "max_drawdown_pct": body.max_drawdown_pct,
        "min_trades": body.min_trades,
        "min_win_rate": body.min_win_rate,
        "max_consecutive_losses": body.max_consecutive_losses,
        "min_avg_trade_pnl": body.min_avg_trade_pnl,
        "min_avg_trade_pnl_enabled": body.min_avg_trade_pnl_enabled,
        "max_stagnation_pct": body.max_stagnation_pct,
        # Window-relative activity gate (non-financial). The operator's
        # min_trades is authoritative when > 0; 0 means "auto".
        # financial_prefilter: the operator's financial filters reject on the
        # APPROXIMATE Cribado metrics only to pick who earns a full Replay.
        "screening_gates": {
            **body.screening_gates.model_dump(exclude_unset=True, exclude_none=True),
            "enabled": True,
            "min_trades": body.min_trades,
            "financial_prefilter": True,
        },
        # SCREENING metadata — inviolable contract for any cache-backed dispatch.
        "result_class": "SCREENING",
        "cache_mode": "nautilus_native",
        "cache_source": "nautilus_native",
        "result_usage": "SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED",
        "generated_strategies": [
            {
                "name": str(s.get("name") or f"{run_id}_{i}"),
                "yaml": yaml.dump(s, allow_unicode=True, default_flow_style=False),
            }
            for i, s in enumerate(strategies)
        ],
    }
    config_json = json.dumps(config_dict, default=str)

    storage = _get_storage()
    try:
        await storage.save_manual_run_config(
            run_id=run_id,
            config_json=config_json,
            date_from=body.date_from,
            date_to=body.date_to,
            initial_capital=body.initial_capital,
            leverage=body.leverage,
            backtest_mode=config.combinator.backtest_mode,
            mode=config.mode,
        )
    except Exception as exc:
        logger.error("Error persistiendo auto nautilus run config en DB: %s", exc)
        _current_run_id = None
        raise HTTPException(status_code=500, detail=f"Error interno al crear run: {exc}")

    db_path = storage._db._path
    try:
        launch_nonce = uuid.uuid4().hex
        await storage.record_batch_launch_lease(run_id, launch_nonce)
        n_proc, n_log_path = _launch_nautilus_worker(venv_python, run_id, db_path, launch_nonce)
    except HTTPException as exc:
        # Phantom-run guard: a raise here must not leave _current_run_id
        # permanently set (every future POST /run would 409 forever with no
        # subprocess to recover from). Mirrors the save_manual_run_config
        # cleanup above. The launcher already raises a structured
        # HTTPException (JD R3 G3.1) — re-raise it AS-IS instead of
        # rewrapping into a generic 500 that loses the detail.
        logger.error("Error lanzando Nautilus auto worker para run %s: %s", run_id, exc.detail)
        _current_run_id = None
        _current_process = None
        try:
            await storage.mark_run_error(run_id, f"Error lanzando worker: {exc.detail}")
        except Exception:
            logger.exception("No se pudo marcar run %s como 'error' tras fallo de launch", run_id)
        raise
    except Exception as exc:
        # Phantom-run guard (JD R3 G1.1): the DB row was already inserted
        # above (status='pending') — a raise here must both clear the
        # in-memory state AND close the DB row as 'error', or it survives
        # forever as a phantom 'pending' run in GET /runs.
        logger.error("Error lanzando Nautilus auto worker para run %s: %s", run_id, exc)
        _current_run_id = None
        _current_process = None
        try:
            await storage.mark_run_error(run_id, f"Error lanzando worker: {exc}")
        except Exception:
            logger.exception("No se pudo marcar run %s como 'error' tras fallo de launch", run_id)
        raise HTTPException(status_code=500, detail=f"Error interno al lanzar worker: {exc}")
    _current_process = n_proc

    async def _watch_auto_nautilus() -> None:
        global _current_run_id, _current_task, _current_process
        try:
            ret = await wait_for_generator_worker(n_proc)
            logger.info("Nautilus auto worker %s exited returncode=%s", run_id, ret)
            if _ws_manager and _storage is not None:
                try:
                    await _complete_batch_watch(_storage, _ws_manager, run_id, "auto", ret)
                except Exception:
                    pass
        except Exception as exc:
            logger.error("Error in Nautilus auto worker watcher run=%s: %s", run_id, exc)
        finally:
            if _current_run_id == run_id:
                _current_run_id = None
                _current_task = None
                _current_process = None

    _current_task = asyncio.create_task(
        _watch_auto_nautilus(),
        name=f"watch-nautilus-auto-{run_id}",
    )
    await _record_batch_launch(storage, run_id, n_proc)
    logger.info(
        "Nautilus auto worker %s launched PID=%s total_strategies=%s — logs: %s",
        run_id, n_proc.pid, total, n_log_path,
    )
    return {
        "run_id": run_id,
        "status": "started",
        "mode": "nautilus_auto",
        "subprocess_pid": n_proc.pid,
        "total_strategies": total,
        # F2: exponer el conteo de violaciones R01-R08 (antes solo iba a logs).
        "semantic_violations": _auto_sem_violations,
    }


@router.post("/run-manual")
async def run_manual(body: RunManualBody) -> dict:
    async with _llm_start_lock:
        await _guard_unresolved_classic(_get_storage())
        return await _run_manual_locked(body)


async def _run_manual_locked(body: RunManualBody) -> dict:
    """Backtestea un YAML manual en un subprocess separado (asíncrono).

    El backtest corre fuera del event loop principal para no generar lag en el
    scheduler de indicadores. Progreso observable vía polling de /runs/{run_id}
    (la DB es la fuente de verdad; el worker escribe directamente en ella).

    Respuesta: { run_id, status, mode, subprocess_pid }
    """
    global _current_run_id, _current_task, _current_process

    if _current_run_id is not None:
        # Verificar si el proceso/task anterior sigue vivo (mismo patrón que /llm/runs)
        if _current_process is not None:
            ret = _current_process.poll()
            if ret is not None:
                _current_process = None
                _current_run_id = None
                _current_task = None
        elif _current_task is not None and _current_task.done():
            _current_run_id = None
            _current_task = None

    if _current_run_id is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Ya hay un run en curso: {_current_run_id}. Usa POST /stop primero.",
        )

    _reject_legacy_engine_or_400(body.use_nautilus)
    if body.combinator.backtest_mode == "full":
        _validate_screening_mode_or_400(body.combinator.backtest_mode)

    storage = _get_storage()
    engine = _get_engine()

    # Generar run_id anticipado
    import time
    run_id = f"gen_manual_{time.time_ns()}"

    # Construir GeneratorConfig (solo para extraer campos del combinator/backtest)
    config = _manual_body_to_generator_config(body)
    _validate_manual_yaml_or_raise(body.yaml_content)

    # Validate Nautilus venv and cache coverage BEFORE any DB write — raises HTTP 400 if missing
    venv_python = _get_nautilus_venv_python()
    _ensure_nautilus_cache_coverage_or_400(
        body.date_from,
        body.date_to,
        imbalance_warmup_days=body.imbalance_warmup_days,
    )

    # NOTE: the Nautilus Cribado unsupported-indicator gate already ran inside
    # _validate_manual_yaml_or_raise() above (shared with /validate-yaml), so a
    # strategy with unsupported indicators has already been rejected (HTTP 422)
    # before reaching this point — no separate gate needed here.

    # Serializar la config completa como JSON para persistir en DB.
    # El worker subprocess la leerá desde config_json y reconstruirá GeneratorConfig.
    import dataclasses as _dc
    config_dict = {
        "mode": "manual",
        "manual_yaml": body.yaml_content,
        "date_from": body.date_from,
        "date_to": body.date_to,
        "initial_capital": body.initial_capital,
        "leverage": body.leverage,
        "slippage_pct": body.slippage_pct,
        "taker_fee": body.taker_fee,
        # Nautilus worker reads fees_pct as PERCENT (0.055 = 0.00055 fraction);
        # stage taker_fee * 100 so non-default fees reach the worker.
        "fees_pct": body.taker_fee * 100,
        "maker_fee": body.maker_fee,
        "imbalance_warmup_days": body.imbalance_warmup_days,
        "combinator": _dc.asdict(config.combinator),
        # Manual = single strategy: forward the SAME permissive filters the legacy
        # manual path uses (_manual_body_to_generator_config) so the Cribado worker
        # shows the one strategy's metrics instead of demoting it with FitnessFilters()
        # defaults (PF>=1.0, trades>=30, ...) it never set. Mirrors the AUTO forward (JD R5).
        "min_profit_factor": 0.0,
        "max_drawdown_pct": 100.0,
        "min_trades": 0,
        "min_win_rate": 0.0,
        "max_consecutive_losses": 9999,
        "min_avg_trade_pnl": -9999.0,
        "max_stagnation_pct": 100.0,
    }
    # SCREENING metadata + generated_strategies for Nautilus worker (single YAML from manual input)
    config_dict["result_class"] = "SCREENING"
    config_dict["cache_mode"] = "nautilus_native"
    config_dict["cache_source"] = "nautilus_native"
    config_dict["result_usage"] = "SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED"
    try:
        _yd = yaml.safe_load(body.yaml_content) or {}
    except Exception:
        _yd = {}
    config_dict["generated_strategies"] = [
        {"name": str(_yd.get("name") or run_id), "yaml": body.yaml_content}
    ]
    config_json = json.dumps(config_dict, default=str)

    # Persistir run pending en DB ANTES de spawnear el worker
    try:
        await storage.save_manual_run_config(
            run_id=run_id,
            config_json=config_json,
            date_from=body.date_from,
            date_to=body.date_to,
            initial_capital=body.initial_capital,
            leverage=body.leverage,
            backtest_mode=config.combinator.backtest_mode,
        )
    except Exception as exc:
        logger.error("Error persistiendo manual run config en DB: %s", exc)
        raise HTTPException(status_code=500, detail=f"Error interno al crear run: {exc}")

    # ── Lanzar worker subprocess ──────────────────────────────────────────────
    db_path = storage._db._path
    data_dir = getattr(engine, "data_dir", "data")

    # ── Nautilus dispatch (legacy engine retired — always Nautilus) ───────────
    # Phantom-run guard (JD R3 G1.1): same gap as AUTO's start_run — the DB row
    # was already inserted above (status='pending'). MANUAL never set
    # _current_run_id/_current_process before this point, so there is no
    # in-memory state to clear here, but the DB row still needs to be closed
    # as 'error' or it survives forever as a phantom 'pending' run.
    try:
        launch_nonce = uuid.uuid4().hex
        await storage.record_batch_launch_lease(run_id, launch_nonce)
        n_proc, n_log_path = _launch_nautilus_worker(venv_python, run_id, db_path, launch_nonce)
    except HTTPException as exc:
        logger.error("Error lanzando Nautilus manual worker para run %s: %s", run_id, exc.detail)
        try:
            await storage.mark_run_error(run_id, f"Error lanzando worker: {exc.detail}")
        except Exception:
            logger.exception("No se pudo marcar run %s como 'error' tras fallo de launch", run_id)
        raise
    except Exception as exc:
        logger.error("Error lanzando Nautilus manual worker para run %s: %s", run_id, exc)
        try:
            await storage.mark_run_error(run_id, f"Error lanzando worker: {exc}")
        except Exception:
            logger.exception("No se pudo marcar run %s como 'error' tras fallo de launch", run_id)
        raise HTTPException(status_code=500, detail=f"Error interno al lanzar worker: {exc}")
    _current_run_id = run_id
    _current_process = n_proc

    async def _watch_nautilus_subprocess() -> None:
        global _current_run_id, _current_task, _current_process
        try:
            ret = await wait_for_generator_worker(n_proc)
            logger.info("Nautilus worker %s exited returncode=%s", run_id, ret)
            if _ws_manager and _storage is not None:
                try:
                    await _complete_batch_watch(_storage, _ws_manager, run_id, 'manual', ret)
                except Exception:
                    pass
        except Exception as exc:
            logger.error("Error in Nautilus worker watcher run=%s: %s", run_id, exc)
        finally:
            if _current_run_id == run_id:
                _current_run_id = None
                _current_task = None
                _current_process = None

    _current_task = asyncio.create_task(
        _watch_nautilus_subprocess(),
        name=f"watch-nautilus-{run_id}",
    )
    await _record_batch_launch(storage, run_id, n_proc)
    logger.info(
        "Nautilus worker %s launched PID=%s — logs: %s",
        run_id, n_proc.pid, n_log_path,
    )
    return {
        "run_id": run_id,
        "status": "started",
        "mode": "nautilus_manual",
        "subprocess_pid": n_proc.pid,
    }


@router.post("/stop")
async def stop_run(body: StopBody) -> dict:
    """Solicita parar el run en curso (auto o manual).

    Si el run corre en subprocess (manual): escribe stop_requested=1 en DB
    (el worker lo detecta en su próximo ciclo de sondeo, ~5s) y también
    llama engine.request_stop() como fallback.

    Si el run corre in-process (auto/combinator legacy): solo llama
    engine.request_stop() directamente.

    No depende de _current_run_id — la DB es la fuente de verdad para runs
    de tipo manual/subprocess, por si el backend fue reiniciado mientras el
    worker seguía activo.
    """
    run_id = body.run_id
    storage = _get_storage()

    # Verificar que el run existe en DB
    try:
        run_row = await storage.get_run_detail(run_id)
    except Exception:
        run_row = None

    # Si no está en DB puede ser un run auto in-process — confiar en _current_run_id
    if run_row is None:
        if _current_run_id is None:
            raise HTTPException(status_code=404, detail=f"Run '{run_id}' no encontrado")
        if run_id != _current_run_id:
            raise HTTPException(
                status_code=400,
                detail=f"run_id '{run_id}' no coincide con el run activo '{_current_run_id}'",
            )
    else:
        db_status = run_row.get("status", "")
        if db_status in TERMINAL_RUN_STATUSES:
            return {"status": "already_terminal", "run_id": run_id, "db_status": db_status}

    # Explicitly clear a recovered batch row without signalling an unknown worker.
    if (run_row is not None and _current_run_id is None and _current_process is None
            and run_row.get('run_type') in ('manual', 'auto')
            and run_row.get('status') in ('pending', 'in_progress', 'running', 'paused')):
        probe = _batch_probe(run_row)
        if probe == 'alive':
            if run_id in _stopping_recovered_batches:
                raise HTTPException(status_code=409, detail='Worker exit cannot be verified while stop is in progress.')
            _stopping_recovered_batches.add(run_id)
            try:
                try:
                    verified = await asyncio.to_thread(_terminate_recovered_batch, run_row['worker_pid'], run_row['worker_created'])
                except OSError:
                    verified = False
                if not verified:
                    raise HTTPException(status_code=409, detail='Worker exit cannot be verified within 10 seconds.')
                if not await storage.stop_verified_batch(run_row):
                    raise HTTPException(status_code=409, detail='Worker state changed; retry after reconciliation.')
                return {'status': 'stopped', 'worker_exit_verified': True}
            finally:
                _stopping_recovered_batches.discard(run_id)
        if probe == 'dead' and not _fresh_batch_heartbeat(run_row):
            if not await storage.interrupt_batch_if_unchanged(run_row):
                raise HTTPException(status_code=409, detail='Worker state changed; retry after reconciliation.')
            return {"status": "already_terminal", "run_id": run_id, "db_status": "interrupted", "worker_exit_verified": True}
        if (any(run_row.get(key) is not None for key in ('worker_pid', 'worker_created', 'launch_nonce', 'launch_started_at'))
                or (run_row.get('worker_heartbeat_at') is not None and not _stale_batch_heartbeat(run_row))
                or probe != 'legacy'):
            raise HTTPException(status_code=409, detail='liveness known but identity unverifiable; wait for exit or lease expiry')
        if not body.force:
            raise HTTPException(status_code=409, detail='Worker liveness is unknown; use force=true to clear explicitly.')
        if not await storage.force_stop_legacy_batch(run_id, run_row.get('worker_heartbeat_at')):
            raise HTTPException(status_code=409, detail='Worker state changed; retry after reconciliation.')
        return {"status": "stop_requested", "run_id": run_id, "worker_exit_verified": False}

    # Señalizar vía DB (para el worker subprocess — funciona aunque backend se reinició)
    try:
        await storage.request_stop(run_id)
    except Exception as exc:
        logger.warning("Error escribiendo stop_requested en DB para run %s: %s", run_id, exc)

    # Terminar el proceso OS directamente si el subprocess manual sigue en memoria.
    # Esto interrumpe inmediatamente la carga síncrona de datos (I/O bloqueante) que
    # no tiene await points y no puede ser cancelada por el mecanismo cooperativo de DB.
    # Si el backend fue reiniciado, _current_process es None — en ese caso el watcher
    # del subprocess detectará stop_requested en DB en su próximo ciclo (~5s).
    if _current_run_id == run_id and _current_process is not None:
        try:
            if _current_process.poll() is None:  # todavía corre
                _current_process.terminate()
                logger.info("Manual worker subprocess terminado via SIGTERM — run_id=%s pid=%s", run_id, _current_process.pid)
        except Exception as exc:
            logger.warning("Error al terminar manual worker subprocess (run %s): %s", run_id, exc)

    # Señalizar el engine en memoria si el run activo coincide (fallback in-process auto)
    if _current_run_id == run_id and _engine is not None:
        try:
            _engine.request_stop()
        except Exception:
            pass

    return {"status": "stop_requested", "run_id": run_id}


def _is_auto_run(run_id: str) -> bool:
    """True si `run_id` pertenece a un run AUTO (prefijo `gen_`).

    MUST-CARRY: `gen_manual_...` también empieza con `gen_` — la exclusión
    explícita es obligatoria o esta función clasificaría runs MANUAL como
    AUTO y rompería su pause/resume (ver useGenerator.js:212-214, mismo
    discriminador usado en el frontend).
    """
    return run_id.startswith("gen_") and not run_id.startswith("gen_manual_")


def _is_subprocess_run(run_id: str) -> bool:
    """True si `run_id` corre como subprocess Nautilus (AUTO o MANUAL).

    Both AUTO (`gen_...`) and MANUAL (`gen_manual_...`) launch via
    `_launch_nautilus_worker` — neither has an in-process engine loop that
    `engine.request_pause/resume()` can actually affect. `gen_manual_`
    already starts with `gen_`, so a single `startswith("gen_")` check
    covers both without the `_is_auto_run` AUTO-only exclusion. LLM runs
    (`llm_...`) are untouched — they use the dedicated
    `/llm/runs/{id}/pause` route, a fully separate code path.
    """
    return run_id.startswith("gen_")


@router.post("/pause")
async def pause_run(body: StopBody) -> dict:
    """Solicita pausar el run en curso.

    AUTO y MANUAL corren en un subprocess Nautilus sin mecanismo de pausa
    cooperativa todavía implementado — rechazo honesto en vez de
    silenciosamente no hacer nada (engine.request_pause() no tiene ningún
    efecto sobre un subprocess separado; ambos lanzan vía
    `_launch_nautilus_worker`, ver JD Round 3 G2).
    """
    global _current_run_id

    if _current_run_id is None:
        raise HTTPException(status_code=404, detail="No hay ningún run en curso")

    if body.run_id != _current_run_id:
        raise HTTPException(
            status_code=400,
            detail=f"run_id '{body.run_id}' no coincide con el run activo '{_current_run_id}'",
        )

    if _is_subprocess_run(_current_run_id):
        raise HTTPException(
            status_code=501,
            detail="Pause no está implementado para runs AUTO/MANUAL (subprocess Nautilus). Usa /stop.",
        )

    engine = _get_engine()
    engine.request_pause()

    return {"status": "pause_requested", "run_id": _current_run_id}


@router.post("/resume")
async def resume_run(body: StopBody) -> dict:
    """Reanuda un run pausado.

    AUTO/MANUAL: ver docstring de pause_run — mismo rechazo honesto.
    """
    global _current_run_id

    if _current_run_id is None:
        raise HTTPException(status_code=404, detail="No hay ningún run en curso")

    if body.run_id != _current_run_id:
        raise HTTPException(
            status_code=400,
            detail=f"run_id '{body.run_id}' no coincide con el run activo '{_current_run_id}'",
        )

    if _is_subprocess_run(_current_run_id):
        raise HTTPException(
            status_code=501,
            detail="Resume no está implementado para runs AUTO/MANUAL (subprocess Nautilus). Usa /stop.",
        )

    engine = _get_engine()
    engine.request_resume()

    return {"status": "resume_requested", "run_id": _current_run_id}


@router.get("/status")
async def get_status() -> dict:
    """Estado del generador: si hay un run en curso o idle.

    AUTO y MANUAL corren como subprocess Nautilus (`_launch_nautilus_worker`)
    — no hay estado in-process; `engine._current_run` es del motor legacy y
    siempre está en None para estos runs, lo que hacía que /status mintiera
    'idle' con un run activo. Fuente de verdad = la misma triple liveness
    que ya usan los watchers (_watch_auto_nautilus / _watch_nautilus_subprocess)
    y stop_run: `_current_run_id` (módulo) + `_current_process.poll()`
    (liveness OS) + fila DB (progreso real, sobrevive reinicio de backend).
    """
    if _current_run_id is None:
        storage = _get_storage()
        batches = await reconcile_batch_workers()
        if not batches:
            return {"status": "idle"}
        run_detail = batches[0]
        return {"status": "running", "progress": _run_detail_to_ws_progress(run_detail['run_id'], run_detail)}

    run_id = _current_run_id
    storage = _get_storage()
    try:
        run_detail = await storage.get_run_detail(run_id)
    except Exception:
        run_detail = None

    if run_detail is None:
        return {"status": "idle"}

    db_status = run_detail.get("status", "")
    process_alive = _current_process is not None and _current_process.poll() is None
    db_non_terminal = db_status in ("pending", "in_progress", "paused")

    if not (process_alive or db_non_terminal):
        return {"status": "idle"}

    return {"status": "running", "progress": _run_detail_to_ws_progress(run_id, run_detail)}


def _run_detail_to_ws_progress(run_id: str, run_detail: dict) -> dict:
    """Map the DB-backed `generator_runs` row shape to the SAME field names
    the WS `generator_progress` payload uses (JD Round 3 G3.3).

    `get_run_detail` returns raw `generator_runs` columns
    (`total_generated`, `total_tested`, `total_passed`, `total_failed`), but
    the frontend's `ProgressPanel` reads the WS-shape keys the watchers
    (`_watch_auto_nautilus` / `_watch_nautilus_subprocess`) send over
    WebSocket instead: `total_strategies`, `tested`, `passed`, `failed`.
    Returning the raw DB row here meant a page reload during an active run
    showed 0/0/0 counters (all key lookups miss) until the next WS push
    corrected them. This keeps `run_id`/`status` (already correct — the
    frontend and the existing tests read those) and adds the WS-named
    aliases so a fresh GET /status reload renders identically to a live WS
    update.
    """
    # run_type here mirrors the LITERAL "auto"/"manual" the watchers put on
    # their WS payload (generator_routes.py:738/944) — NOT the DB `run_type`
    # column (defaults to 'combinator', a different vocabulary), so a page
    # reload reports the same value a live WS update would.
    if run_id.startswith("gen_manual_"):
        ws_run_type = "manual"
    elif run_id.startswith("gen_"):
        ws_run_type = "auto"
    else:
        ws_run_type = run_detail.get("run_type")

    return {
        "run_id": run_detail.get("run_id", run_id),
        "status": run_detail.get("status", ""),
        "run_type": ws_run_type,
        "total_strategies": run_detail.get("total_generated", 0),
        "tested": run_detail.get("total_tested", 0),
        "passed": run_detail.get("total_passed", 0),
        "failed": run_detail.get("total_failed", 0),
        "elapsed_seconds": run_detail.get("elapsed_seconds", 0),
        "estimated_remaining_seconds": 0,
        "current_strategy": "",
    }


async def _experiment_record(run_id: str) -> dict:
    from backend.generator.experiment_registry import build_experiment

    conn = _get_storage()._db._conn

    async def rows(sql: str) -> list[dict]:
        async with conn.execute(sql, (run_id,)) as cursor:
            names = [col[0] for col in cursor.description]
            return [dict(zip(names, row)) for row in await cursor.fetchall()]

    runs = await rows('SELECT * FROM generator_runs WHERE run_id = ?')
    if not runs:
        raise HTTPException(status_code=404, detail='Run not found')
    strategies = await rows('SELECT id, strategy_name, yaml_content, fitness_json, llm_provider, llm_model FROM generator_strategies WHERE run_id = ? ORDER BY id')
    iterations = await rows('SELECT iteration, outcome FROM llm_iterations WHERE run_id = ? ORDER BY iteration')
    intents = await rows('SELECT request_payload_sha256, instruction_sha256 FROM strategy_intents WHERE run_id = ?')
    attempts = await rows('SELECT attempt_id, status, nautilus_run_id, artifact_dir, receipt_sha256 FROM fresh_validation_attempts WHERE run_id = ? ORDER BY rank, attempt_no')
    for strategy in strategies:
        try:
            fase_c = await asyncio.to_thread(_classify_robustness, strategy)
            strategy['robustness'] = {'fase_c': fase_c, 'wfo_oos': 'missing', 'dsr': 'missing', 'pbo': 'missing'}
        except Exception as exc:
            logger.exception('Experiment robustness check failed for strategy %s', strategy['id'])
            strategy['robustness'] = {'fase_c': 'error', 'reason': type(exc).__name__, 'wfo_oos': 'missing', 'dsr': 'missing', 'pbo': 'missing'}
    return build_experiment(runs[0], strategies, iterations, intents[0] if intents else {}, attempts)


@router.get('/runs/{run_id}/experiment')
async def get_experiment(run_id: str) -> dict:
    return await _experiment_record(run_id)


@router.get('/experiments/compare')
async def compare_experiment_runs(runs: str = '') -> dict:
    from backend.generator.experiment_registry import compare_experiments

    ids = [value.strip() for value in runs.split(',')]
    if not 2 <= len(ids) <= 5 or any(not value for value in ids) or len(set(ids)) != len(ids):
        raise HTTPException(status_code=400, detail='Provide 2 to 5 distinct run IDs')
    records = []
    for run_id in ids:
        records.append(await _experiment_record(run_id))
    return compare_experiments(records)


@router.get("/runs")
async def list_runs(limit: int = Query(default=20, ge=1, le=100)) -> list[dict]:
    """Lista los últimos N runs del generador."""
    storage = _get_storage()
    return await storage.get_runs(limit=limit)


def _full_replay_window(config: dict) -> tuple:
    """Resolve a complete, internally consistent inclusive Replay window."""
    from datetime import date, timedelta

    start, end = config.get("date_from"), config.get("date_to")
    design, holdout = config.get("design_window"), config.get("holdout_window")
    if design is None and holdout is None:
        return start, end
    if design is None and isinstance(holdout, dict) and not holdout.get("date_to"):
        return start, None
    try:
        if design is not None or holdout is not None:
            if not isinstance(holdout, dict) or (design is not None and not isinstance(design, dict)):
                return None, None
            design_start = date.fromisoformat(start)
            design_end = date.fromisoformat(end)
            holdout_start = date.fromisoformat(holdout["date_from"])
            holdout_end = date.fromisoformat(holdout["date_to"])
            if ((design is not None and (start != design.get("date_from") or end != design.get("date_to")))
                    or design_start > design_end or holdout_start != design_end + timedelta(days=1)
                    or holdout_start > holdout_end):
                return None, None
            end = holdout["date_to"]
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first > last or first.isoformat() != start or last.isoformat() != end:
            return None, None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, None
    return start, end


@router.get("/runs/{run_id}")
async def get_run(run_id: str) -> dict:
    """Detalle de un run con lista de estrategias (sin equity curves)."""
    storage = _get_storage()
    run = await storage.get_run_detail(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' no encontrado")
    config = await storage.get_run_config_dict(run_id)
    full_from, full_to = _full_replay_window(config)
    run["full_replay_window"] = {"date_from": full_from, "date_to": full_to}
    # JD-R5 follow-up: the detail payload embeds a strategies list carrying raw
    # profit_factor / fitness_json (with real inf for a zero-loss strategy). Sanitize
    # them like the other endpoints so no consumer of this route hits the inf->null bug.
    if isinstance(run.get("strategies"), list):
        run["strategies"] = [_sanitize_inf_metrics(s) for s in run["strategies"]]
    return run


@router.get("/runs/{run_id}/strategies")
async def get_run_strategies(
    run_id: str,
    passed_only: bool = Query(default=True),
) -> list[dict]:
    """Lista estrategias de un run con métricas (sin equity curves).

    Args:
        passed_only: Si True (default), solo retorna las que pasaron filtros.
    """
    storage = _get_storage()
    run = await storage.get_run_detail(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' no encontrado")

    strategies = run.get("strategies", [])
    if passed_only:
        strategies = [s for s in strategies if s.get("passes_filters") == 1]

    # FIX B1: sanitize non-finite profit_factor/sortino to a finite sentinel so the
    # UI can render/sort them (Pydantic would otherwise null the inf).
    return [_sanitize_inf_metrics(s) for s in strategies]


@router.get("/strategies/{strategy_id}")
async def get_strategy(strategy_id: int) -> dict:
    """Detalle completo de una estrategia (incluye equity curve y YAML)."""
    storage = _get_storage()
    strategy = await storage.get_strategy_detail(strategy_id)
    if strategy is None:
        raise HTTPException(
            status_code=404, detail=f"Estrategia {strategy_id} no encontrada"
        )
    # FIX B1: sanitize non-finite profit_factor/sortino to a finite sentinel (see
    # get_run_strategies) so the detail panel renders "∞" instead of a nulled value.
    return _sanitize_inf_metrics(strategy)


def _classify_robustness(row: dict) -> str:
    """Classify persisted receipt evidence; caller controls threading and errors."""
    from backend.generator.storage import production_yaml_stem
    from backend_nautilus.live.robustness_gate import RobustnessReceiptRejected, check_robustness_receipt

    stem = production_yaml_stem(row.get('strategy_name') or '')
    yaml = row.get('yaml_content') or ''
    hashes = frozenset(hashlib.sha256(text.encode('utf-8')).hexdigest() for text in (yaml, yaml.replace('\n', os.linesep))) if yaml else frozenset()
    present = any(_RESULTS_DIR.glob(f'scenarios_{stem}_*/scenarios.json'))
    try:
        check_robustness_receipt(stem, results_root=str(_RESULTS_DIR), lane='production-save', strategy_yaml_sha256s=hashes)
    except RobustnessReceiptRejected as exc:
        return 'rejected' if exc.bound_fresh_verdicts else ('stale_or_unbound' if present else 'missing')
    return 'validated'


def _run_feature_enabled(config: object, flag: str) -> bool:
    """Flag de Generator persistido en el run (designer.features); ausente ⇒ OFF."""
    designer = config.get('designer') if isinstance(config, dict) else None
    features = designer.get('features') if isinstance(designer, dict) else None
    return isinstance(features, dict) and features.get(flag) is True


@router.get("/strategies/{strategy_id}/research")
async def strategy_research(strategy_id: int) -> dict:
    """Proyección informativa, habilitada por la configuración persistida del run."""
    storage = _get_storage()
    row = await storage.get_strategy_by_id(strategy_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Not Found")
    config = await storage.get_run_config_dict(row.get('run_id') or '')
    if not _run_feature_enabled(config, 'research_record_v1'):
        raise HTTPException(status_code=404, detail="Not Found")
    iterations = await storage.get_run_iterations(row.get('run_id') or '')
    return await _research_record_for(storage, row, config, iterations)


async def _research_record_for(storage: Any, row: dict, config: dict, iterations: list[dict]) -> dict:
    """Arma el research record de una estrategia (sin gate: lo aplica el llamador)."""
    from backend.generator.research_record import build_candidate_research_record

    strategy_id = row.get('id')
    iteration = next((item for item in iterations if item.get('iteration') == row.get('iteration_number') and item.get('strategy_id') == strategy_id), {})
    try:
        fitness = json.loads(row.get('fitness_json') or '{}')
    except (ValueError, TypeError):
        fitness = {}
    fitness = fitness if isinstance(fitness, dict) else {}
    receipt = fitness.get('replay_approval')
    replay = {}
    full_from, full_to = _full_replay_window(config)
    if (isinstance(receipt, dict) and receipt.get('source') == 'fresh_replay'
            and receipt.get('nautilus_run_id')
            and receipt.get('nautilus_run_id') == fitness.get('promoted_to_nautilus_run_id')
            and full_from and full_to
            and receipt.get('date_from') == full_from
            and receipt.get('date_to') == full_to):
        replay = {'result_class': 'VALIDATED', 'approval': receipt.get('verdict'),
                  'raw_yaml_sha256': receipt.get('raw_yaml_sha256'),
                  'nautilus_run_id': receipt.get('nautilus_run_id'),
                  'receipt_sha256': receipt.get('receipt_sha256'), 'economics': receipt.get('economics')}
    # Never mix a classic verdict and a different milestone's binding.
    candidate = await storage.get_validated_candidate(row.get('run_id') or '')
    if not replay and candidate and candidate.get('strategy_id') == strategy_id:
        try:
            export = await storage.get_validated_candidate_export(row.get('run_id') or '')
            if export and export.get('strategy_id') == strategy_id:
                fresh = export.get('fresh_receipt') or {}
                replay = {'result_class': 'VALIDATED', 'raw_yaml_sha256': export.get('fresh_artifact_raw_yaml_sha256'),
                          'candidate_id': export.get('candidate_id'), 'attempt_id': export.get('attempt_id'),
                          'receipt_sha256': export.get('receipt_sha256'),
                          'nautilus_run_id': fresh.get('nautilus_run_id'), 'economics': fresh.get('economics')}
        except Exception as exc:
            replay = {'binding_error': type(exc).__name__}
    # Only explicit scalar economics are exposed, never arbitrary receipt content.
    economics = replay.get('economics')
    replay['economics'] = {key: value for key, value in economics.items()
                           if key in ('initial_capital', 'leverage', 'taker_fee', 'maker_fee', 'slippage_pct', 'fees_pct', 'maker_fees_pct')
                           and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)} if isinstance(economics, dict) else {}
    return build_candidate_research_record(row, iteration, config, replay)


@router.get("/strategies/{strategy_id}/research/export-manifest")
async def strategy_research_export_manifest(strategy_id: int) -> dict:
    """Artefacto descriptivo de transferencia; no es aprobación de Campaigns."""
    record = await strategy_research(strategy_id)
    if record['fresh_replay']['yaml_binding'] == 'MISMATCH':
        raise HTTPException(status_code=409, detail='yaml_binding_mismatch')
    config = await _get_storage().get_run_config_dict(record['generator_run_id'])
    config = config if isinstance(config, dict) else {}
    receipt_economics = record['fresh_replay']['economics']
    # Only scalar, explicitly named IS/economics fields may leave the Generator.
    def persisted(key: str, kinds: tuple) -> object:
        value = receipt_economics.get(key, config.get(key)) if kinds == (int, float) else config.get(key)
        return value if isinstance(value, kinds) and not isinstance(value, bool) and (not isinstance(value, (int, float)) or math.isfinite(value)) else 'UNKNOWN'

    return {
        'schema_version': 1,
        'artifact_kind': 'generator_transfer_artifact_not_campaign_approval',
        'strategy_id': strategy_id, 'run_id': record['generator_run_id'],
        'yaml_raw_sha256': record['yaml']['raw_sha256'],
        'canonical_sha256': record['yaml']['canonical_sha256'],
        'yaml_binding': record['fresh_replay']['yaml_binding'],
        'fresh_replay': {key: record['fresh_replay'][key] for key in ('result_class', 'approval')},
        'window': {key: persisted(key, (str,)) for key in ('date_from', 'date_to')},
        'economics': {key: persisted(key, (int, float)) for key in
                      ('initial_capital', 'leverage', 'taker_fee', 'maker_fee', 'slippage_pct', 'fees_pct', 'maker_fees_pct')},
        **{key: record['fresh_replay'][key] for key in ('nautilus_run_id', 'candidate_id', 'attempt_id', 'receipt_sha256')},
        'economics_units': {'initial_capital': 'USDT', 'leverage': 'multiplier', 'taker_fee': 'fraction', 'maker_fee': 'fraction', 'slippage_pct': 'percent', 'fees_pct': 'percent', 'maker_fees_pct': 'percent'},
        'generated_by': 'generator_llm',
    }


@router.get("/llm/runs/{run_id}/capabilities")
async def llm_run_capabilities(run_id: str) -> dict:
    """Qué vistas tiene un run, para que la UI no pida endpoints que sólo darían 404.

    Solo lectura y aditivo: los endpoints gateados conservan su 404 con el flag OFF.
    """
    storage = _get_storage()
    milestone = await storage.get_milestone(run_id) is not None
    # Un milestone puede existir sin fila en generator_runs: sigue siendo un milestone.
    if not milestone and not await storage.get_run_config_dict(run_id) and not await storage.get_run_detail(run_id):
        raise HTTPException(status_code=404, detail="Not Found")
    config = await storage.get_run_config_dict(run_id) if not milestone else {}
    return {
        'run_id': run_id,
        'milestone': milestone,
        'quality_dashboard': _run_feature_enabled(config, 'quality_dashboard_v1'),
        'research_record': _run_feature_enabled(config, 'research_record_v1'),
    }


@router.get("/llm/runs/{run_id}/quality")
async def llm_run_quality(run_id: str) -> dict:
    """Reporte de calidad del Generador (M7): solo datos persistidos, sin métricas financieras."""
    return (await _quality_bundle(_get_storage(), run_id))[2]


async def _quality_bundle(storage, run_id: str) -> tuple[dict, dict, dict]:
    """(run, config, reporte) de una sola lectura; 404 si falta el run o el flag está OFF."""
    from backend.generator.quality_report import build_quality_report

    run = await storage.get_run_detail(run_id)
    config = await storage.get_run_config_dict(run_id) if run else None
    if not run or not _run_feature_enabled(config, 'quality_dashboard_v1'):
        raise HTTPException(status_code=404, detail="Not Found")
    iterations = await storage.get_run_iterations(run_id)
    records = []
    for strategy in run.get('strategies', []) if isinstance(run, dict) else []:
        row = await storage.get_strategy_by_id(strategy.get('id')) if strategy.get('id') is not None else None
        if row is not None:
            records.append(await _research_record_for(storage, row, config, iterations))
    return run, config, build_quality_report({**run, 'config': config}, iterations, records)


@router.get("/llm/runs/{run_id}/quality/compare/{other_run_id}")
async def llm_run_quality_compare(run_id: str, other_run_id: str) -> dict:
    """Compara la calidad de dos runs (M7 5.7.2); ambos con quality_dashboard_v1 persistido."""
    from backend.generator.quality_report import compare_quality_runs

    if run_id == other_run_id:
        raise HTTPException(status_code=422, detail="Compare two distinct runs")
    storage = _get_storage()
    # Cada lado pasa por el mismo gate (404) y el corpus sale de la misma lectura que su reporte.
    run_a, config_a, report_a = await _quality_bundle(storage, run_id)
    run_b, config_b, report_b = await _quality_bundle(storage, other_run_id)
    return compare_quality_runs(run_a, config_a, report_a, run_b, config_b, report_b)


@router.get("/llm/runs/{run_id}/quality.md", response_class=PlainTextResponse)
async def llm_run_quality_markdown(run_id: str) -> str:
    """Mismo reporte de calidad en Markdown determinístico."""
    from backend.generator.quality_report import render_quality_markdown

    return render_quality_markdown(await llm_run_quality(run_id))


@router.get("/strategies/{strategy_id}/search-risk")
async def strategy_search_risk(strategy_id: int) -> dict:
    """Resumen descriptivo de evidencia persistida, sin alterar promoción."""
    from backend.generator.search_risk import build_search_risk

    storage = _get_storage()
    row = await storage.get_strategy_by_id(strategy_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Estrategia {strategy_id} no encontrada")
    run_id = row.get('run_id') or ''
    run = await storage.get_run_detail(run_id)
    config = await storage.get_run_config_dict(run_id) or {}
    iterations = await storage.get_run_iterations(run_id)
    iteration = row.get('iteration_number')
    strategies = run.get('strategies', []) if isinstance(run, dict) else None
    candidates = None
    if strategies is not None and isinstance(iteration, int):
        candidates = sum(1 for item in strategies if isinstance(item.get('iteration_number'), int) and item['iteration_number'] <= iteration)
    fase_c = _classify_robustness(row)
    return build_search_risk(row, config, iterations, candidates, fase_c)


@router.get("/strategies/{strategy_id}/yaml", response_class=PlainTextResponse)
async def get_strategy_yaml(strategy_id: int) -> str:
    """Retorna el YAML de una estrategia como text/plain (para download)."""
    storage = _get_storage()
    yaml_content = await storage.get_strategy_yaml(strategy_id)
    if yaml_content is None:
        raise HTTPException(
            status_code=404, detail=f"Estrategia {strategy_id} no encontrada"
        )
    return yaml_content


@router.post("/strategies/{strategy_id}/save")
async def save_strategy_to_production(strategy_id: int) -> dict:
    """Copia el YAML de la estrategia al directorio de producción.

    Usa el strategies_dir configurado en el engine.

    Change 3 — HARD GATE: refuses to save a SCREENING result unless it has a recorded
    fresh Nautilus replay (promoted_to_nautilus_run_id in fitness_json).
    SCREENING results without a validated lineage are approximate — they cannot reach
    production without a fresh Replay Nautilus run confirming their edge.
    """
    engine = _get_engine()
    storage = _get_storage()

    # Change 3: SCREENING → production hard gate.
    # FAIL-CLOSED: if we cannot read the strategy row, we cannot verify it is safe
    # to promote — refuse rather than silently skipping the gate (a swallowed read
    # error must NOT let an unvalidated SCREENING result reach production).
    try:
        row = await storage.get_strategy_by_id(strategy_id)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Cannot verify production-save gate for strategy {strategy_id}: {exc}",
        )

    if row is not None:
        # Historical rejected drafts were stamped LEGACY before their iteration
        # outcome was recorded. Check that outcome before any LEGACY exemption.
        iteration = row.get("iteration_number")
        if iteration is not None:
            try:
                iterations = await storage.get_run_iterations(row["run_id"])
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"No se pudo verificar la iteración LLM: {exc}")
            # Outcomes that never reached Cribado: parse, validation, provider error or dry run.
            pre_screening = {"fail_parse", "fail_validate", "fail_provider", "skipped"}
            if any(item.get("iteration") == iteration and item.get("outcome") in pre_screening for item in iterations):
                raise HTTPException(status_code=422, detail="La estrategia fue rechazada antes de Cribado y no puede guardarse en producción.")
        # S29: reject duplicate/merge evaluation keys in the stored raw YAML
        # before it can reach the production strategies directory.
        _row_yaml = row.get("yaml_content") or ""
        try:
            _row_yaml_dict = yaml.safe_load(_row_yaml)
        except yaml.YAMLError as exc:
            raise HTTPException(status_code=422, detail=f"Estrategia con YAML inválido: {exc}") from exc
        if isinstance(_row_yaml_dict, dict):
            _reject_duplicate_evaluation_or_400(
                _row_yaml, _row_yaml_dict,
                source=str(row.get("strategy_name") or strategy_id),
            )
        # REPLAY APPROVAL BLOCK: a fresh Replay whose metrics failed the
        # operator's own filters must not be saved as an approved strategy.
        # Rows without the key (everything stored before replay approval
        # existed) fall through to the pre-existing gates unchanged.
        try:
            _approval = (json.loads(row.get("fitness_json") or "{}") or {}).get("replay_approval")
        except Exception:
            _approval = None
        if isinstance(_approval, dict) and _approval.get("verdict") == "REJECTED":
            _checks = _approval.get("checks")
            failed_filters = [
                str(check.get("filter"))
                for check in (_checks if isinstance(_checks, list) else [])
                if isinstance(check, dict) and check.get("passed") is False
            ]
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "REPLAY_APPROVAL_REJECTED",
                    "message": (
                        "The fresh Replay Nautilus of this strategy did not meet the run's "
                        "filters: " + (", ".join(failed_filters) or "unknown") + ". It cannot "
                        "be saved as approved. Adjust the strategy or the filters and "
                        "validate again."
                    ),
                    "strategy_id": strategy_id,
                    "failed_filters": failed_filters,
                    "replay_approval": _approval,
                },
            )

        # FAIL-CLOSED on an absent/unknown result_class. Before, a NULL stamp fell
        # back to "LEGACY" and BYPASSED the fresh-replay gate — but every new result
        # in this architecture is SCREENING (legacy engine retired), so a missing
        # stamp is almost certainly an un-stamped SCREENING, and letting it through
        # would push an approximate/unvalidated PnL to production. Only an EXPLICIT
        # 'LEGACY' (v11-migrated genuine old row) or 'VALIDATED' bypasses the gate;
        # SCREENING and anything unknown/absent are gated.
        result_class = (row.get("result_class") or "").upper()
        _gate_applies = result_class not in ("LEGACY", "VALIDATED")
        if _gate_applies:
            fitness_json_raw = row.get("fitness_json") or "{}"
            try:
                fitness_json = json.loads(fitness_json_raw)
            except Exception:
                fitness_json = {}
            has_validated_lineage = bool(fitness_json.get("promoted_to_nautilus_run_id"))
            if not has_validated_lineage:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "error": "SCREENING_PRODUCTION_GATE",
                        "message": (
                            "Cannot save this result to production without a validated "
                            "fresh Nautilus replay. SCREENING (and un-stamped) results are "
                            "approximate; their PnL/WR cannot be trusted for production.\n\n"
                            "Required action: click 'Validate fresh' on this strategy row to "
                            "launch a fresh Nautilus replay (cache_mode=none). Once the replay "
                            "completes and promotion is recorded, saving to production is allowed."
                        ),
                        "result_class": result_class or "UNKNOWN",
                        "strategy_id": strategy_id,
                        "action_required": "Run fresh Nautilus replay via 'Validate fresh', then save.",
                    },
                )

    # Gate 6C (belt-and-braces, strict-on-evidence / defer-on-absence): before
    # writing the YAML to the production strategies dir, check for a FRESH,
    # content-bound Fase C stress-scenario receipt for THIS exact strategy.
    #
    # Ladder-ordering fact (see design.md): run_scenarios_nautilus.py resolves
    # the YAML from backend/signals/strategies (its default --strategies-dir),
    # which for a Generator strategy only exists AFTER this very save — so a
    # receipt CANNOT exist yet on a strategy's first save. A strict
    # fail-closed-on-absence gate here would deadlock the documented ladder
    # (promote -> save -> Fase C sweep -> paper). We therefore hard-block ONLY
    # when CURRENT, content-bound evidence says this exact YAML already failed
    # Fase C; absence/staleness/hash-mismatch defers to the launcher (still the
    # fail-closed authority for the paper/testnet-exec lanes) and the save
    # proceeds with a warning. No server-side escape hatch — see design.md
    # Decision #8 (ROBUSTNESS_GATE_ACCEPT_CAUTION is a verdict-policy knob
    # honored via the shared resolver, not a bypass).
    robustness_status = "unvalidated"
    robustness_reason: str | None = None
    if row is not None:
        yaml_content_for_gate = row.get("yaml_content") or ""
        strategy_name_for_gate = row.get("strategy_name") or ""
        try:
            from backend.generator.storage import production_yaml_stem
            from backend_nautilus.live.robustness_gate import (
                RobustnessReceiptRejected,
                check_robustness_receipt,
            )
        except ImportError:
            robustness_reason = "gate_unavailable"
            logger.error(
                "Gate 6C robustness-receipt check unavailable (backend_nautilus not "
                "importable) for strategy %d — proceeding with robustness='unvalidated'.",
                strategy_id,
            )
        else:
            receipt_stem = production_yaml_stem(strategy_name_for_gate)
            # save_strategy_to_production writes yaml_content in TEXT MODE
            # ("w"), which translates "\n" -> os.linesep and leaves any
            # existing "\r" UNTOUCHED (Python text-mode write does NOT
            # pre-collapse "\r\n" first) -- CRLF-in-DB content becomes
            # "\r\r\n" on disk on Windows. The sweep hashes the ON-DISK
            # bytes, so we must replicate the text-mode translation EXACTLY
            # (translate "\n" only) rather than normalizing to a single CRLF
            # first, or CRLF-in-DB content silently fails to bind. Bind
            # against BOTH the raw DB content and its os.linesep-translated
            # form.
            _lf_hash = hashlib.sha256(yaml_content_for_gate.encode("utf-8")).hexdigest()
            _disk_form = yaml_content_for_gate.replace("\n", os.linesep)
            _crlf_hash = hashlib.sha256(_disk_form.encode("utf-8")).hexdigest()
            has_receipt_evidence = any(
                _RESULTS_DIR.glob(f"scenarios_{receipt_stem}_*/scenarios.json")
            )
            try:
                check_robustness_receipt(
                    receipt_stem,
                    results_root=str(_RESULTS_DIR),
                    lane="production-save",
                    strategy_yaml_sha256s=frozenset({_lf_hash, _crlf_hash}),
                )
            except RobustnessReceiptRejected as exc:
                if exc.bound_fresh_verdicts:
                    # Current, content-bound evidence says THIS YAML already
                    # failed Fase C stress scenarios — known-bad evidence must
                    # never reach the production dir.
                    raise HTTPException(
                        status_code=422,
                        detail={
                            "error": "PROMOTION_ROBUSTNESS_REJECTED",
                            "message": exc.message,
                            "strategy_id": strategy_id,
                            "best_verdict": exc.best_verdict,
                            "bound_verdicts": list(exc.bound_fresh_verdicts),
                            "action_required": (
                                f"Run {exc.rerun_cmd} until promotion_gate=ROBUST "
                                "(or CAUTION with ROBUSTNESS_GATE_ACCEPT_CAUTION=1), "
                                "then retry saving to production."
                            ),
                        },
                    )
                # Absence / stale / hash-mismatch-only — the normal pre-sweep
                # state. The launcher remains the fail-closed authority for
                # paper/testnet-exec; defer here rather than deadlocking the
                # documented promote -> save -> sweep -> paper ladder.
                robustness_reason = (
                    "stale_or_unbound" if has_receipt_evidence else "no_receipt"
                )
                logger.warning(
                    "Gate 6C: no current, acceptable Fase C stress-scenario receipt "
                    "found for strategy %d ('%s') — proceeding with "
                    "robustness='unvalidated' (%s). %s",
                    strategy_id, receipt_stem, robustness_reason, exc.message,
                )
            else:
                robustness_status = "validated"

    try:
        path = await storage.save_strategy_to_production(
            strategy_id, engine.strategies_dir
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error al guardar: {exc}")

    response = {
        "strategy_id": strategy_id,
        "path": path,
        "status": "saved",
        "robustness": robustness_status,
    }
    if robustness_reason is not None:
        response["robustness_reason"] = robustness_reason
    return response


@router.get("/strategies/{strategy_id}/replay-approval-preflight")
async def replay_approval_preflight(strategy_id: int) -> dict:
    """Say BEFORE a full-window Replay whether its approval can be evaluated.

    The Replay is tick-level and can take hours. The promote gate needs the
    owning run's date window and operator filters; if they are missing the
    approval would fail closed only after the Replay finished. This cheap,
    read-only check lets the UI refuse to launch instead.
    """
    from dataclasses import asdict

    from backend.generator.replay_approval import (
        ReplayApprovalError,
        operator_filters_from_run_config,
        validate_operator_filters,
    )

    storage = _get_storage()
    row = await storage.get_strategy_by_id(strategy_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Estrategia {strategy_id} no encontrada")
    config = await storage.get_run_config_dict(row.get("run_id") or "")
    date_from, date_to = _full_replay_window(config)
    result: dict = {"strategy_id": strategy_id, "date_from": date_from, "date_to": date_to}
    if not date_from or not date_to:
        return {**result, "ready": False, "reason": "no_date_window"}
    filters = operator_filters_from_run_config(config)
    if filters is None:
        return {**result, "ready": False, "reason": "no_operator_filters"}
    try:
        validate_operator_filters(filters)
    except ReplayApprovalError:
        return {**result, "ready": False, "reason": "invalid_operator_filters"}
    unsupported = _replay_unvalidatable_indicators(row.get("yaml_content") or "")
    if unsupported:
        return {**result, "ready": False, "reason": "replay_cannot_validate",
                "unsupported_indicators": unsupported}
    return {**result, "ready": True, "filters": asdict(filters), "fidelity_refresh": True}


def _replay_unvalidatable_indicators(yaml_content: str) -> list[str]:
    """Indicadores que el planner del Replay no mapea: el run terminaría EXPERIMENTAL.

    Usa el mismo planner y los mismos argumentos que el CLI del Replay, así que
    anticipa su `unsupported_indicators` sin correr el motor. Si la estrategia no
    se puede planear acá, no bloquea: el Replay sigue siendo la autoridad.
    """
    try:
        from backend_nautilus.backtest.actor_planner import PlannerMode
        from backend_nautilus.signals.planning import plan_with_indicator_operands
        from backend_nautilus.signals.strategy_loader import parse_strategy_dict

        from backend_nautilus.signals.strategy_loader import reject_duplicate_evaluation_keys

        document = yaml.safe_load(yaml_content)
        reject_duplicate_evaluation_keys(yaml_content, document, source="replay-preflight")
        strategy = parse_strategy_dict(document, source="replay-preflight")
        if strategy is None:
            return []
        plan = plan_with_indicator_operands(
            [strategy], mode="precise", planner_mode=PlannerMode.WARN,
        )
        return sorted({ref.key for ref in plan.unsupported})
    except Exception:
        logger.warning("Replay preflight: no se pudo planear la estrategia", exc_info=True)
        return []


async def _fidelity_state(*, start: bool = False) -> dict:
    from backend.generator.fidelity_refresh import request_status
    try:
        return await asyncio.to_thread(request_status, _replay_python(), start=start)
    except Exception:
        logger.exception("Generator fidelity preparation unavailable")
        raise HTTPException(status_code=503, detail="Fidelity preparation unavailable; check the Nautilus environment and server log")


@router.get("/fidelity-gates")
async def fidelity_gates_status() -> dict:
    """Estado observable; nunca inicia pruebas desde un GET."""
    return await _fidelity_state()


@router.post("/fidelity-gates")
async def start_fidelity_gates() -> dict:
    """Inicia o comparte la misma verificación usada para Replay."""
    return await _fidelity_state(start=True)


@router.post("/strategies/{strategy_id}/prepare-replay")
async def prepare_candidate_replay(strategy_id: int) -> dict:
    """Actualiza gates si hace falta; el cliente espera ready antes del Replay."""
    preflight = await replay_approval_preflight(strategy_id)
    if not preflight["ready"]:
        raise HTTPException(status_code=422, detail=preflight["reason"])
    return await _fidelity_state(start=True)


@router.post("/strategies/{strategy_id}/promote")
async def record_fresh_promotion(strategy_id: int, body: PromoteFreshBody) -> dict:
    """PR3 narrow: Record promotion metadata linking a Generator SCREENING result
    (nautilus_native cache) to a fresh Nautilus replay run (cache_mode=none).
    Reuses the existing fitness_json blob (no new DB column).
    The actual fresh launch is performed by the caller (UI) via POST
    /api/nautilus/backtest/run (reuse of canonical nautilus launch machinery).
    On success the UI follows up with this mark so lineage is persisted and
    visible on re-load / expand (in fitness_json.promoted_to_nautilus_run_id).
    Enforces the promotion ladder: SCREENING rows are the only ones that should
    ever call this; fresh replay is the gate to VALIDATED.

    HARD GATE: before recording lineage, verifies the referenced run_id is a
    fresh replay that genuinely validated (status=done, cache_mode=none,
    execution_mode=nautilus_trade_fill, result_class=VALIDATED). Without this,
    a still-running / errored / cache-based / non-canonical / non-validated run
    could unlock production for a SCREENING strategy. FAIL CLOSED on any
    ambiguity (run not found, engine unavailable, fields missing).
    """
    try:
        from backend_nautilus.api.backtest_routes import get_run_validation_state, get_run_replay_evidence
    except ImportError:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "NAUTILUS_ENGINE_UNAVAILABLE",
                "message": (
                    "Cannot verify promotion: Nautilus engine (backend_nautilus) is not "
                    "importable. Re-run the fresh Nautilus replay and retry promotion once "
                    "the engine is available."
                ),
                "strategy_id": strategy_id,
                "nautilus_run_id": body.nautilus_run_id,
            },
        )

    evidence = get_run_replay_evidence(body.nautilus_run_id)
    if evidence:
        state = {**evidence['context'], 'status': evidence['status'],
                 'result_class': evidence['result_class']}
    else:
        # Diagnostic state may explain a missing or running run, but never authorizes.
        diagnostic = get_run_validation_state(body.nautilus_run_id)
        if diagnostic is not None and diagnostic.get('status') == 'done':
            raise HTTPException(status_code=422, detail={
                'error': 'REPLAY_APPROVAL_UNAVAILABLE',
                'message': 'Verified Replay evidence unavailable; nothing was recorded.',
            })
        state = diagnostic
    if state is None:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "PROMOTION_RUN_NOT_FOUND",
                "message": (
                    f"Run '{body.nautilus_run_id}' was not found (it may have been evicted "
                    "or the backend restarted). Re-run the fresh Nautilus replay and retry "
                    "promotion immediately after it completes."
                ),
                "strategy_id": strategy_id,
                "nautilus_run_id": body.nautilus_run_id,
            },
        )

    failed_condition = None
    if state["status"] != "done":
        failed_condition = f"status={state['status']!r} (expected 'done')"
    elif state["cache_mode"] != "none":
        failed_condition = f"cache_mode={state['cache_mode']!r} (expected 'none' — fresh replay, not Cribado/cache)"
    elif state["execution_mode"] != "nautilus_trade_fill":
        failed_condition = (
            f"execution_mode={state['execution_mode']!r} "
            "(expected 'nautilus_trade_fill' — the canonical SimulatedExchange path)"
        )
    elif state["result_class"] != "VALIDATED":
        failed_condition = f"result_class={state['result_class']!r} (expected 'VALIDATED')"

    if failed_condition is not None:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "PROMOTION_RUN_NOT_VALIDATED",
                "message": (
                    f"Run '{body.nautilus_run_id}' did not pass validation: {failed_condition}. "
                    "Only a fresh Replay Nautilus run that completed and passed gates as "
                    "VALIDATED can unlock production promotion."
                ),
                "strategy_id": strategy_id,
                "nautilus_run_id": body.nautilus_run_id,
                "failed_condition": failed_condition,
            },
        )

    storage = _get_storage()

    # IDENTITY GATE: the run is VALIDATED, but is it a validation of THIS strategy?
    # Without this, a VALIDATED run for strategy A could unlock production for an
    # unrelated SCREENING strategy B ("validate A, promote B"). Compare the YAML the
    # run executed against the YAML of the strategy row being promoted, via a
    # formatting-robust fingerprint (the "Validate fresh" flow launches the fresh run
    # with the row's own yaml_content, so a legitimate promotion matches exactly).
    # FAIL CLOSED if identity can't be established on either side.
    try:
        strat_row = await storage.get_strategy_by_id(strategy_id)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Cannot verify promotion identity for strategy {strategy_id}: {exc}",
        )
    if (strat_row is None or evidence.get('run_id') != body.nautilus_run_id
            or type(state.get('strategy_id')) is not int
            or state.get('strategy_id') != strategy_id
            or state.get('generator_run_id') != strat_row.get('run_id')):
        raise HTTPException(status_code=422, detail={
            'error': 'PROMOTION_IDENTITY_MISMATCH',
            'message': 'Replay association does not match the saved strategy and its owner.',
        })
    row_fp = None
    if strat_row is not None:
        from backend_nautilus.api.backtest_routes import yaml_identity_fingerprint
        row_fp = yaml_identity_fingerprint(strat_row.get("yaml_content") or "")
    run_fp = state.get("yaml_fingerprint")
    if not row_fp or not run_fp or row_fp != run_fp:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "PROMOTION_IDENTITY_MISMATCH",
                "message": (
                    f"Run '{body.nautilus_run_id}' is VALIDATED but does not match the "
                    f"strategy being promoted (id={strategy_id}). The validated run must be a "
                    "fresh replay of THIS strategy's exact YAML. Re-run 'Validate fresh' on "
                    "this strategy row and promote the run it launches."
                ),
                "strategy_id": strategy_id,
                "nautilus_run_id": body.nautilus_run_id,
                "reason": (
                    "row_yaml_unreadable" if not row_fp
                    else "run_yaml_unavailable" if not run_fp
                    else "yaml_fingerprint_mismatch"
                ),
            },
        )

    # WINDOW GATE: the run validates THIS strategy's exact YAML, but does it validate
    # it over the SAME date window the strategy was screened on? A fresh replay of the
    # right strategy on a DIFFERENT period is validating a different thing. Compare the
    # fresh run's window against the screening run's config window (exact string match,
    # robust — the legit UI flow launches the fresh run with the screening run's own
    # dates). FAIL CLOSED if either window is missing.
    run_from = state.get("date_from")
    run_to = state.get("date_to")
    screen_cfg = await storage.get_run_config_dict(strat_row.get("run_id") or "") if strat_row else {}
    screen_from, screen_to = _full_replay_window(screen_cfg)
    if not run_from or not run_to or not screen_from or not screen_to or \
            run_from != screen_from or run_to != screen_to:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "PROMOTION_WINDOW_MISMATCH",
                "message": (
                    f"Run '{body.nautilus_run_id}' is VALIDATED for THIS strategy but over a "
                    f"different date window ({run_from}→{run_to}) than the screening "
                    f"({screen_from}→{screen_to}). The validated run must cover the same period "
                    "the strategy was screened on. Re-run 'Validate fresh' from this strategy row."
                ),
                "strategy_id": strategy_id,
                "nautilus_run_id": body.nautilus_run_id,
                "run_window": [run_from, run_to],
                "screening_window": [screen_from, screen_to],
            },
        )

    from backend.generator.replay_approval import ReplayApprovalError, run_economics
    try:
        economics, defaulted_economics = run_economics(screen_cfg)
        expected_economics = {**economics,
            'capital': screen_cfg.get('initial_capital') if screen_cfg.get('initial_capital') is not None else 500,
            'leverage': screen_cfg.get('leverage') if screen_cfg.get('leverage') is not None else 5}
        mismatched = [key for key, value in expected_economics.items() if state.get(key) != value]
    except (ReplayApprovalError, TypeError, OverflowError):
        mismatched = ['invalid_run_economics']
    if mismatched:
        raise HTTPException(status_code=422, detail={
            'error': 'PROMOTION_ECONOMICS_MISMATCH',
            'message': 'Replay economics do not match the owning run; no promotion was recorded.',
            'reason': ', '.join(mismatched),
        })

    # REPLAY APPROVAL: the run is a faithful Replay of THIS strategy over THIS
    # window. Now re-apply the operator's filters of the owning run on its
    # metrics. Cribado only pre-filtered on approximate numbers; this is the
    # only place an "approved" verdict can come from. FAIL CLOSED: without the
    # operator's filters or complete Replay evidence nothing is recorded.
    from backend.generator.replay_approval import (
        ReplayApprovalError,
        operator_filters_from_run_config,
        replay_approval as _replay_approval,
    )

    def _approval_unavailable(reason: str) -> HTTPException:
        return HTTPException(
            status_code=422,
            detail={
                "error": "REPLAY_APPROVAL_UNAVAILABLE",
                "message": (
                    f"Cannot evaluate the operator's filters on run '{body.nautilus_run_id}': "
                    f"{reason}. Nothing was recorded. Re-run 'Validate fresh' on this strategy."
                ),
                "strategy_id": strategy_id,
                "nautilus_run_id": body.nautilus_run_id,
                "reason": reason,
            },
        )

    operator_filters = operator_filters_from_run_config(screen_cfg)
    if operator_filters is None:
        raise _approval_unavailable("the owning run stored no operator filters")
    metrics = evidence.get("metrics")
    if (not isinstance(metrics, dict) or metrics.get("date_from") != run_from
            or metrics.get("date_to") != run_to):
        raise _approval_unavailable("Replay artifact window missing or mismatched")
    try:
        start, end = date.fromisoformat(run_from), date.fromisoformat(run_to)
        days = metrics.get("processed_aggtrade_days_utc")
        if (start.isoformat() != run_from or end.isoformat() != run_to or end < start
                or not isinstance(days, list) or len(days) != (end - start).days + 1
                or any(day != (start + timedelta(days=i)).isoformat() for i, day in enumerate(days))):
            raise _approval_unavailable("Replay processed aggTrade days do not cover the full window")
    except (ValueError, TypeError, OverflowError):
        raise _approval_unavailable("Replay processed aggTrade days do not cover the full window")
    try:
        approval = _replay_approval(
            evidence.get("metrics"),
            evidence.get("equity_curve"),
            evidence.get("trades"),
            operator_filters,
            run_from,
            run_to,
            body.nautilus_run_id,
        )
    except ReplayApprovalError as exc:
        raise _approval_unavailable(str(exc))

    approval['economics'] = expected_economics
    approval['defaulted_economics'] = defaulted_economics
    try:
        await storage.record_strategy_promotion(
            strategy_id, body.nautilus_run_id, replay_approval=approval
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to record promotion: {exc}")
    return {
        "strategy_id": strategy_id,
        "promoted_to": body.nautilus_run_id,
        "status": "recorded",
        "replay_approval": approval,
    }


@router.delete("/runs/{run_id}")
async def delete_run(run_id: str) -> dict:
    """Elimina un run y todas sus estrategias."""
    if _current_run_id == run_id:
        raise HTTPException(
            status_code=409,
            detail=f"No se puede eliminar el run '{run_id}' mientras está en curso.",
        )
    storage = _get_storage()
    if any(row['run_id'] == run_id for row in await reconcile_batch_workers()):
        raise HTTPException(status_code=409, detail=f"No se puede eliminar el run '{run_id}': worker activo o desconocido.")
    from backend.generator.run_recovery import reconcile_classic
    if any(item[0] == run_id for item in await reconcile_classic(storage)):
        raise HTTPException(status_code=409, detail=f"No se puede eliminar el run '{run_id}': worker activo o desconocido.")
    deleted = await storage.delete_run(run_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' no encontrado")
    return {"run_id": run_id, "status": "deleted"}


@router.get("/catalog")
async def get_catalog() -> list[dict]:
    """Retorna el catálogo completo de indicadores disponibles.

    Formato por indicador:
      name, module, role, timeframes, data_type, available_in,
      direction, family, description
    """
    engine = _get_engine()
    catalog_entries = engine.combinator._catalog

    result = []
    for entry in catalog_entries:
        result.append({
            "name": entry.get("name", ""),
            "module": entry.get("module", ""),
            "role": entry.get("role", ""),
            "timeframes": entry.get("timeframes", []),
            "data_type": entry.get("data_type", ""),
            "available_in": entry.get("available_in", ["fast", "precise", "full"]),
            "direction": entry.get("direction", "BOTH"),
            "family": entry.get("family", ""),
            "description": entry.get("description_template", ""),
        })

    return result


# ── Endpoints LLM (proveedores, modelos, health-check) ───────────────────────

def _populate_runtime_catalog(run_config, engine, use_nautilus, *, legacy_no_exclusions=False, fixed_exclusions=None):
    """Build the exact admission snapshot, also used to measure preflight prompts."""
    if run_config.catalog_snapshot.get("allowed_catalog"):
        return run_config.catalog_snapshot.get("excluded_families", {})
    excluded = (fixed_exclusions if fixed_exclusions is not None else
                {} if legacy_no_exclusions else
                _feed_exclusions(getattr(engine, "data_dir", "data"), run_config.date_from, run_config.date_to))
    from backend.backtest.indicator_availability import merge_generator_family_exclusions
    excluded = merge_generator_family_exclusions(excluded, run_config.indicator_filters)
    allowed_modules = list(run_config.indicator_filters.get("modules", ["general", "orderflow", "technical"]))
    runtime_registry = getattr(engine, "_indicator_registry", None)
    if runtime_registry is None:
        raise RuntimeError("El backend principal no tiene IndicatorRegistry inicializado; no se puede construir el catalog_snapshot para el worker subprocess.")
    allowed_catalog = build_allowed_catalog_from_registry(
        registry=runtime_registry, modules=allowed_modules, backtest_mode=run_config.backtest_mode,
        use_nautilus=use_nautilus, has_liquidation_data="liquidations" not in excluded,
    )
    from backend.backtest.indicator_availability import generator_feed_family_matches
    allowed_catalog = {mod: [ind for ind in indicators if not any(generator_feed_family_matches(family, ind["name"]) for family in excluded)]
                       for mod, indicators in allowed_catalog.items()}
    if not legacy_no_exclusions or excluded:
        run_config.catalog_snapshot["excluded_families"] = excluded
    run_config.catalog_snapshot["allowed_catalog"] = {
        mod: [{key: ind[key] for key in ("name", "module", "type", "description")} for ind in indicators]
        for mod, indicators in allowed_catalog.items()
    }
    run_config.catalog_snapshot["allowed_modules"] = allowed_modules
    run_config.catalog_snapshot["backtest_mode"] = run_config.backtest_mode
    return excluded


def _preflight_prompt_builder(body, lane=None, *, windows=None):
    """Build the same effective catalog used by admission, without persistence."""
    from backend.generator.llm_designer.prompt_builder import PromptBuilder
    run = _build_llm_run_config(body, "llm_preflight")
    request = body.strategy_request
    intent = None
    if request is not None:
        intent = StrategyIntent.seal(request)
        run.direction = request.direction.value
        run.trigger_timeframes = [value.value for value in request.trigger_timeframes]
        run.context_timeframes = [value.value for value in request.context_timeframes]
        run.date_from = request.date_window.date_from.isoformat()
        run.date_to = request.date_window.date_to.isoformat()
        run.initial_capital = request.economics.initial_capital
        run.leverage = request.economics.leverage
        run.slippage_pct = request.economics.slippage_pct
        run.taker_fee = request.economics.taker_fee
        run.maker_fee = request.economics.maker_fee
        run.backtest_mode = request.execution_constraints.backtest_mode
        run.max_iterations = request.execution_constraints.max_iterations
        run.indicator_filters["modules"] = [value.value for value in request.allowed_modules]
    use_nautilus = request.execution_constraints.use_nautilus if request is not None else body.use_nautilus
    if not isinstance(getattr(_engine, "data_dir", None), (str, Path)):
        raise RuntimeError("Directorio de datos del catálogo no disponible")
    if lane == 'milestone':
        from datetime import date
        from backend.generator.fresh_window import split_design_holdout_window
        if windows is None:
            design, holdout = split_design_holdout_window(date.fromisoformat(run.date_from), date.fromisoformat(run.date_to))
            windows = {'design_window': {'date_from': design[0].isoformat(), 'date_to': design[1].isoformat()},
                       'holdout_window': {'date_from': holdout[0].isoformat(), 'date_to': holdout[1].isoformat()}}
        run.design_window = windows['design_window']
        run.holdout_window = windows['holdout_window']
        run.date_from, run.date_to = run.design_window['date_from'], run.design_window['date_to']
    _populate_runtime_catalog(run, _engine, use_nautilus)
    return PromptBuilder(run, _build_designer_config(body), use_nautilus=use_nautilus,
                         strategy_intent=intent)


def _composition_problems(run, builder):
    from backend.generator.composition_viability import check_viability
    from backend.generator.llm_designer.composition import CompositionRules
    if run.composition is None:
        return []
    try:
        rules = CompositionRules.from_dict(run.composition)
    except ValueError as exc:
        return [{'message_es': str(exc)}]
    return check_viability(rules, builder._get_allowed_catalog())


def _preflight_prompt_tokens(body):
    """Measure the worker's first prompt without creating a run or provider."""
    prompt = _preflight_prompt_builder(body).build_request(1, [])
    # All providers use the same local len(text) / 4 approximation.
    return max(1, (len(prompt.system_prompt) + sum(len(m.content) for m in prompt.messages)) // 4)


def _preflight_cost_bound(body, model, fallback_model=None):
    """Estima el gasto local máximo bajo las ventanas y tarifas del catálogo."""
    from inspect import signature
    from backend.generator.llm_designer.hypothesis_planner import HypothesisPlanner
    from backend.llm.base import LLMRequest
    from backend.llm.cost_tracker import maximum_attempt_cost
    from backend.llm.retry import with_retry

    unavailable = {"upper_bound_usd": None, "worst_case_usd": None, "realistic_estimate_usd": None, "breakdown": None, "cap_below_bound": None,
                   "message": "No se puede estimar el límite con el modelo o los tokens indicados."}
    iterations = (body.strategy_request.execution_constraints.max_iterations
                  if body.strategy_request is not None else body.run_config.max_iterations)
    if model is None or body.designer.max_tokens <= 0 or iterations <= 0:
        return unavailable
    models = [model] + ([fallback_model] if fallback_model is not None else [])
    attempts = signature(with_retry).parameters['max_retries'].default
    planner_calls = 1 + signature(HypothesisPlanner).parameters['max_retries'].default
    planner_tokens = LLMRequest.__dataclass_fields__['max_tokens'].default
    repair_calls = _build_designer_config(body).semantic_repair_attempts
    critic_tokens = max(64, min(1500, body.designer.max_tokens))

    def call_cost(output):
        cost = maximum_attempt_cost(models, output)
        return None if cost is None else attempts * cost

    designer_cost = call_cost(body.designer.max_tokens)
    planner_cost = call_cost(planner_tokens) if body.designer.planner_mode == 'separate' else 0
    critic_cost = call_cost(critic_tokens) if body.designer.critic_mode == 'llm' else 0
    if any(value is None for value in (designer_cost, planner_cost, critic_cost)):
        return unavailable
    breakdown = {'designer': iterations * designer_cost,
                 'planner': iterations * planner_calls * planner_cost,
                 'repair': iterations * max(0, repair_calls) * designer_cost,
                 'critic': iterations * critic_cost}
    # The credit switch can repeat one logical request after a billable failed call.
    if fallback_model is not None:
        breakdown['fallback_switch'] = max(designer_cost, planner_cost, critic_cost)
    total = sum(breakdown.values())
    realistic = None
    try:
        prompt_tokens = _preflight_prompt_tokens(body)
        cfg = _build_designer_config(body)
        # Aggregate per-iteration usage includes repairs: these are proxies, not
        # separate measurements of history, feedback or the repair rate.
        output_mean = {'gpt': 500, 'claude': 2600}.get(model.family, 4200)
        output = min(body.designer.max_tokens, output_mean)
        history_budget = max(0, int(model.context_window * cfg.context_window_budget) - prompt_tokens)
        def base_cost(inp, out):
            return (inp * model.input_price_per_1m + out * model.output_price_per_1m) / 1_000_000
        classic = body.generator_features is not None
        embedded_overhead = 15000 if body.designer.planner_mode == 'embedded' else 0
        designer = sum(base_cost(prompt_tokens + embedded_overhead + min(history_budget, 5000 * min(i, max(0, cfg.max_context_turns))), output)
                       for i in range(iterations))
        # Milestone's aggregate curve already includes repairs. K1 saw 0.5
        # repairs/iteration; K2 saw none, so embedded uses a blended proxy.
        repair_rate = 0.25 if body.designer.planner_mode == 'embedded' else 0.5
        repair = repair_rate * designer if classic and repair_calls > 0 else 0
        planner = base_cost(8056, 2054) if planner_cost else 0
        critic = base_cost(4000, min(critic_tokens, 500)) if critic_cost else 0
        realistic = designer + repair + iterations * (planner + critic)
    except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
        logger.warning("No se pudo estimar el prompt de preflight: %s", exc)
    below = None if realistic is None else body.designer.max_budget_usd < realistic
    return {'upper_bound_usd': total, 'worst_case_usd': total, 'realistic_estimate_usd': realistic,
            'breakdown': breakdown, 'cap_below_bound': below,
            'message': ('El presupuesto configurado es inferior a la estimación realista.' if below else ''),
            'tier_pricing_known': all(m.tier_pricing_known for m in models)}


def _feed_exclusions(data_dir, date_from: str, date_to: str) -> dict:
    """Exclusiones conservadoras compartidas entre preflight y admisión."""
    from backend.backtest.indicator_availability import generator_feed_exclusions
    return generator_feed_exclusions(data_dir, date_from, date_to)


def _holdout_oi_error(holdout: dict, require_oi: bool = True) -> str | None:
    """Comprueba nombres de archivos en la misma raíz que usa Replay."""
    from backend_nautilus.api import backtest_routes
    from backend_nautilus.backtest.data_coverage import historical_feed_coverage
    from backend_nautilus.api.fresh_run_artifacts import FRESH_PREROLL_DAYS
    from datetime import timedelta

    data_dir = backtest_routes._PROJECT_ROOT / backtest_routes._DATA_DIR
    start = date.fromisoformat(holdout["date_from"]) - timedelta(days=FRESH_PREROLL_DAYS)
    coverage = historical_feed_coverage(data_dir, "btcusdt", start.isoformat(), holdout["date_to"])
    missing = coverage["feeds"]["oi_history"]["missing_dates"]
    if require_oi and missing:
        return "Faltan archivos OI del precalentamiento o holdout para Replay: " + ", ".join(sorted(missing))
    missing = coverage["feeds"]["aggTrades"]["missing_dates"]
    if missing:
        return "Faltan archivos aggTrades del precalentamiento o holdout para Replay: " + ", ".join(sorted(missing))
    return None


def _ensure_holdout_oi_or_400(holdout: dict, require_oi: bool = True) -> None:
    message = _holdout_oi_error(holdout, require_oi)
    if message:
        raise HTTPException(status_code=400, detail=message)


def _retired_claude_message(body: LLMRunBody) -> str | None:
    from backend.llm.catalog import get_provider_info

    model = body.designer.model
    if body.designer.provider not in ("anthropic", "opencode_zen") or not model or not model.startswith("claude-"):
        return None
    models = get_provider_info(body.designer.provider).models
    if model in models and not models[model].deprecated:
        return None
    current = sorted(key for key, info in models.items() if key.startswith("claude-") and not info.deprecated)
    return f"Modelo Claude '{model}' no disponible. Modelos actuales: {', '.join(current)}"


@router.post("/llm/preflight")
async def _llm_launch_preflight_route(body: LLMRunBody, lane: Literal['milestone', 'classic'] = 'milestone') -> dict:
    # The preflight also builds a prompt and checks cache coverage; keep all
    # of its synchronous IO off the event loop.
    async with _llm_start_lock:
        return await asyncio.to_thread(llm_launch_preflight, body, lane)


def llm_launch_preflight(body: LLMRunBody, lane: str = 'milestone') -> dict:
    """Comprueba requisitos sin escribir DB ni hacer llamadas al proveedor."""
    from backend.generator.fitness import effective_llm_fitness_targets
    from backend.llm.catalog import load_catalog
    from backend.llm.factory import list_available_providers

    windows = {}
    split_error = None
    if lane == 'milestone':
        from datetime import date
        from backend.generator.fresh_window import split_design_holdout_window
        try:
            request_window = body.strategy_request.date_window if body.strategy_request else body.run_config
            design, holdout = split_design_holdout_window(
                date.fromisoformat(str(request_window.date_from)), date.fromisoformat(str(request_window.date_to)))
            windows = {
                'design_window': {'date_from': design[0].isoformat(), 'date_to': design[1].isoformat()},
                'holdout_window': {'date_from': holdout[0].isoformat(), 'date_to': holdout[1].isoformat()},
            }
            body = body.model_copy(deep=True)
            body.run_config.date_from, body.run_config.date_to = design[0].isoformat(), design[1].isoformat()
            if body.strategy_request is not None:
                request = body.strategy_request
                body.strategy_request = request.model_copy(update={'date_window': request.date_window.model_copy(
                    update={'date_from': design[0], 'date_to': design[1]})})
            _validate_activity_window(body.run_config.date_from, body.run_config.date_to,
                                      body.run_config.screening_gates,
                                      int(body.run_config.fitness_targets.get('min_trades', 10)))
        except ValueError as exc:
            split_error = str(exc)
    cache = {"ready": split_error is None, "coverage_method": "content_check", "missing_dates": []}
    if split_error is None:
        try:
            _ensure_nautilus_cache_coverage_or_400(
                body.run_config.date_from, body.run_config.date_to,
                imbalance_warmup_days=body.run_config.imbalance_warmup_days,
            )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
            cache.update(detail)
            cache["ready"] = False
    catalog = load_catalog()
    provider = catalog.get(body.designer.provider)
    if body.designer.model or provider is None:
        model_id = body.designer.model
    else:
        from backend.config import settings
        from backend.llm.factory import _default_model_for
        model_id = _default_model_for(body.designer.provider, settings)
    model = provider.models.get(model_id) if provider else None
    available_providers = list_available_providers()
    configured = any(p["provider"] == body.designer.provider and p["configured"]
                     for p in available_providers)
    fallback_configured = any(p["provider"] == "openai" and p["configured"]
                              for p in available_providers)
    model_available = model is not None and not model.deprecated
    critic_tokens = (max(64, min(1500, body.designer.max_tokens))
                     if body.designer.critic_mode == 'llm' else 0)
    cost = {
        "currency": "USD", "max_budget_usd": body.designer.max_budget_usd,
        "total_estimate_available": False,
        "output_only_upper_usd": (
            (body.strategy_request.execution_constraints.max_iterations if body.strategy_request is not None
             else body.run_config.max_iterations) * (body.designer.max_tokens + critic_tokens)
            * model.output_price_per_1m / 1_000_000 if model_available else None
        ),
        "note": "Output tokens only, excluding variable input, retries and price tiers; not a total quote or guaranteed cap.",
    }
    fallback_model = (catalog.get('openai').models.get('gpt-6.1-sol')
                      if body.designer.provider == 'opencode_zen'
                      and body.designer.provider_fallback == 'openai' and fallback_configured
                      and catalog.get('openai') else None)
    cost.update(_preflight_cost_bound(body, model if model_available else None, fallback_model))
    # Modos que agregan llamadas por iteración: el crítico LLM (tope conocido) se suma;
    # el planner separate se declara porque su tope de salida no es del designer.
    extra = []
    if critic_tokens:
        extra.append("includes the advisory LLM critic call per iteration")
    if body.designer.planner_mode == 'separate':
        extra.append("excludes the separate planner call per iteration")
    if extra:
        text = "; ".join(extra)
        cost["note"] += " " + text[0].upper() + text[1:] + "."
    launch = _preflight_launch_checks(body)
    archetypes = body.run_config.enabled_archetypes
    check_archetype = bool(archetypes and set(archetypes) == {'positioning_squeeze_continuation'})
    if (body.run_config.composition is not None or check_archetype) and not split_error:
        try:
            builder = _preflight_prompt_builder(body, lane, windows=windows if lane == 'milestone' else None)
            launch['config_errors'].extend(p['message_es'] for p in _composition_problems(builder._run, builder))
        except (ValueError, RuntimeError, TypeError, AttributeError) as exc:
            launch['config_errors'].append(f'No se pudo comprobar la configuración: {exc}')
    if split_error:
        launch["config_errors"].append(split_error)
    retired_message = _retired_claude_message(body)
    if retired_message:
        launch["config_errors"].append(retired_message)
    date_from, date_to = body.run_config.date_from, body.run_config.date_to
    if body.strategy_request is not None:
        date_from = body.strategy_request.date_window.date_from.isoformat()
        date_to = body.strategy_request.date_window.date_to.isoformat()
    try:
        data_dir = getattr(_engine, "data_dir", None)
        from backend.backtest.indicator_availability import merge_generator_family_exclusions
        excluded_families = merge_generator_family_exclusions(
            _feed_exclusions(data_dir, date_from, date_to) if isinstance(data_dir, (str, Path)) else {},
            body.run_config.indicator_filters)
        if not split_error and lane == 'milestone':
            holdout_error = _holdout_oi_error(windows['holdout_window'])
            if holdout_error:
                launch['config_errors'].append(holdout_error)
    except ValueError:
        # Invalid dates are already reported by launch config validation.
        excluded_families = None
    launch_ready = (launch["milestone_configured"] and launch["engine_available"]
                    and launch["run_in_progress"] is None and not launch["config_errors"])
    fidelity = _llm_fidelity_status(_FIDELITY_NOT_READY not in launch['config_errors'])
    return {"ready": cache["ready"] and configured and model_available and launch_ready,
            "fidelity": fidelity,
            **windows,
            "cache": cache, "provider": {"configured": configured,
            "model_available": model_available, "model": model_id}, "cost": cost,
            "launch": launch, "excluded_families": excluded_families,
            "provider_fallback": {"mode": body.designer.provider_fallback,
                                  "target": "openai/gpt-6.1-sol", "configured": fallback_configured},
            "effective_fitness_targets": effective_llm_fitness_targets(body.run_config.fitness_targets),
            **({"prefilter_min_pf": body.run_config.screening_gates.prefilter_min_pf}
               if body.run_config.screening_gates.prefilter_min_pf is not None else {})}


_FIDELITY_NOT_READY = "Fidelity gates summary stale/untested; run scripts/run_fidelity_gates.py"


def _replay_python() -> str:
    from backend_nautilus.api.backtest_routes import _resolve_nautilus_python
    return _resolve_nautilus_python()


def _fidelity_gate_ready() -> bool:
    """Use the Replay environment and its canonical read-only authority checker."""
    try:
        python = _replay_python()
        summary = os.environ.get("RTB_FIDELITY_GATES_SUMMARY", str(_PROJECT_ROOT / "fidelity_gates_summary.json"))
        result = subprocess.run(
            [str(python), "-B", "-c", "import json,sys; from pathlib import Path; from backend.generator.fidelity_refresh import check_evidence; print(json.dumps(check_evidence(Path(sys.argv[1]))))", summary],
            cwd=str(_PROJECT_ROOT), capture_output=True, text=True, timeout=30,
        )
        return result.returncode == 0 and json.loads(result.stdout).get("gate_status") == "passed"
    except (OSError, ValueError, subprocess.SubprocessError, HTTPException):
        return False


def _llm_fidelity_status(ready: bool) -> dict:
    """Presentation only; the independent launch authority remains unchanged."""
    if ready:
        return {'status': 'ready', 'message_es': 'Verificación de fidelidad aprobada.'}
    try:
        from backend.generator.fidelity_refresh import request_status
        state = request_status(_replay_python())
    except Exception:
        logger.exception('No se pudo consultar la verificación de fidelidad')
        return {'status': 'failed', 'message_es': 'No se pudo consultar la verificación de fidelidad. Revisá el registro del servidor.'}
    status = {'running': 'refreshing', 'failed': 'failed', 'interrupted': 'failed'}.get(state.get('status'), 'missing_or_stale')
    messages = {'refreshing': 'Verificación de fidelidad en curso.',
                'failed': 'La verificación de fidelidad falló o fue interrumpida. Revisá el registro del servidor.',
                'missing_or_stale': 'Falta evidencia vigente de fidelidad.'}
    return {'status': status, 'message_es': messages[status],
            **({'started_at': state['started_at']} if state.get('started_at') else {})}


def _ensure_milestone_coordinator() -> bool:
    """Bind when a summary exists; launch still requires current passing evidence."""
    global _milestone_coordinator
    with _coordinator_lock:
        if _milestone_coordinator is not None:
            return True
        if _storage is None or _current_run_id is not None:
            return False
        try:
            from backend.generator.milestone_runtime import build_productive_coordinator
            coordinator = build_productive_coordinator(
                _storage, Path(__file__).resolve().parents[2],
                fresh_ready=lambda: asyncio.to_thread(_fidelity_gate_ready),
            )
            _milestone_coordinator = coordinator
            return True
        except Exception:
            logger.exception('No se pudo inicializar la validación milestone con evidencia de fidelidad')
            return False


def _preflight_launch_checks(body: LLMRunBody) -> dict:
    """Same launch requirements as POST /llm/milestones, read-only (JD-B-106).

    Reuses the launch's own checks without mutating the start-lock globals: a
    finished process is reported as not running but is not cleared here.
    """
    engine_message = None
    try:
        _get_nautilus_venv_python()
    except HTTPException as exc:
        engine_message = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    running = None
    if _current_run_id is not None:
        if _current_process is not None:
            alive = _current_process.poll() is None
        elif _current_task is not None:
            alive = not _current_task.done()
        else:
            alive = True
        running = _current_run_id if alive else None
    try:
        config_errors = list(_build_llm_run_config(body, "llm_preflight").validate())
    except Exception as exc:  # same failure the launch reports as 400
        config_errors = [f"Configuración inválida: {exc}"]
    fidelity_ready = _fidelity_gate_ready()
    if not fidelity_ready:
        config_errors.append(_FIDELITY_NOT_READY)
    coordinator_message = None
    if fidelity_ready and _milestone_coordinator is None and not _ensure_milestone_coordinator():
        coordinator_message = 'No se pudo inicializar la validación milestone; revisá el registro del servidor.'
    return {
        "milestone_configured": _milestone_coordinator is not None,
        **({"coordinator_message": coordinator_message} if coordinator_message else {}),
        "engine_available": engine_message is None,
        "engine_message": engine_message,
        "run_in_progress": running,
        "config_errors": config_errors,
    }


@router.get("/llm/providers")
async def llm_list_providers() -> dict:
    """Lista todos los proveedores LLM y si estan configurados.

    No expone ni loguea API keys.
    """
    from backend.config import settings
    from backend.llm.factory import list_available_providers

    return {
        "providers": list_available_providers(),
        "default": settings.llm_default_provider,
    }


@router.get("/llm/models")
async def llm_list_models(provider: str = Query(..., description="Nombre del proveedor")) -> dict:
    """Lista los modelos disponibles de un proveedor especifico.

    Query param: provider=anthropic|openai|google
    """
    from backend.llm.factory import list_available_models, list_providers

    supported = list_providers()
    if provider not in supported:
        raise HTTPException(
            status_code=404,
            detail=f"Proveedor '{provider}' no soportado. Disponibles: {supported}",
        )

    models = list_available_models(provider)
    return {"provider": provider, "models": models}


class LLMHealthBody(BaseModel):
    provider: str


@router.post("/llm/health-check")
async def llm_health_check(body: LLMHealthBody) -> dict:
    """Ejecuta health-check sobre un provider especifico."""
    from backend.llm.factory import get_provider

    try:
        provider = get_provider(body.provider)
        result = await provider.health_check()
        return {
            "ok": result.get("ok", False),
            "provider": body.provider,
            "latency_ms": result.get("latency_ms", 0.0),
            "detail": result.get("detail", ""),
        }
    except Exception as exc:
        return {"ok": False, "provider": body.provider, "latency_ms": 0.0, "detail": str(exc)}


@router.get("/llm/cost")
async def llm_cost_report() -> dict:
    """Retorna el reporte de uso y costo estimado de llamadas LLM en esta sesion."""
    from backend.llm.cost_tracker import cost_tracker
    return cost_tracker.get_report()


# ── Endpoints LLM — runs autónomos ───────────────────────────────────────────

@router.post("/llm/runs")
async def start_llm_run(body: LLMRunBody, request: Request = None) -> dict:
    async with _llm_start_lock:
        return await _start_llm_run_locked(body, http_request=request)


@router.post("/llm/milestones")
async def start_screening_milestone(body: MilestoneRunBody, request: Request = None) -> dict:
    """Start the server-owned workflow whose terminal boundary is VALIDATED."""

    async with _llm_start_lock:
        if _milestone_coordinator is None:
            await asyncio.to_thread(_ensure_milestone_coordinator)
        if _milestone_coordinator is None:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Fresh validation is not configured; set RTB_FIDELITY_GATES_SUMMARY "
                    "to an existing fidelity summary before starting a milestone"
                ),
            )
        if not await asyncio.to_thread(_fidelity_gate_ready):
            raise HTTPException(status_code=400, detail=_FIDELITY_NOT_READY)
        return await _start_llm_run_locked(body, screening_milestone=True, http_request=request)


async def _start_llm_run_locked(
    body: LLMRunBody | MilestoneRunBody, *, screening_milestone: bool = False, http_request: Request | None = None
) -> dict:
    """Inicia un run LLM autónomo en un subprocess separado.

    El proceso pesado (backtest + LLM loop) corre fuera del event loop
    principal para no generar lag en el scheduler de indicadores.
    Progreso observable vía polling de /llm/runs/{run_id}/status (DB).
    WebSocket progress no disponible en modo subprocess.
    """
    global _current_run_id, _current_task, _current_process

    retired_message = _retired_claude_message(body)
    if retired_message:
        raise HTTPException(status_code=400, detail=retired_message)

    from backend.generator.storage import StrategyIntentConflictError
    storage = _get_storage()
    supplied_request = getattr(body, "strategy_request", None)
    legacy_request = getattr(body, "_legacy_request", None)
    if supplied_request is not None:
        try:
            if legacy_request is None:
                prior = await storage.find_idempotent_request(supplied_request)
            else:
                prior = await storage.find_idempotent_request(supplied_request, legacy_request=legacy_request)
        except StrategyIntentConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    if _current_run_id is not None:
        # Verificar si el proceso/task anterior sigue vivo
        if _current_process is not None:
            ret = _current_process.poll()
            if ret is not None:
                # Proceso terminó — limpiar
                _current_process = None
                _current_run_id = None
                _current_task = None
        elif _current_task is not None and _current_task.done():
            _current_run_id = None
            _current_task = None

    # Preserve request idempotency for its own run; other unresolved owners block.
    allowed = prior[0] if supplied_request is not None and prior is not None else _current_run_id
    await _guard_unresolved_classic(storage, allowed_run_id=allowed)

    if _current_run_id is not None and (
        supplied_request is None or prior is None or prior[0] != _current_run_id
    ):
        raise HTTPException(
            status_code=409,
            detail=f"Ya hay un run en curso: {_current_run_id}. Usa POST /llm/runs/{{id}}/stop primero.",
        )

    _reject_legacy_engine_or_400(
        body.use_nautilus if supplied_request is None else True
    )

    engine = _get_engine()
    run_id = f"llm_{uuid.uuid4().hex[:12]}"

    # Construir configs
    try:
        run_config = _build_llm_run_config(body, run_id)
        designer_config = _build_designer_config(body)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Configuración inválida: {exc}")

    intent = None
    request = supplied_request
    if screening_milestone:
        # Reject retired modes before the request assembler's stricter Literal
        # validation, using the same response as ordinary LLM admission.
        _validate_screening_mode_or_400(run_config.backtest_mode)
        from backend.generator.request_assembler import assemble_strategy_request

        request = assemble_strategy_request(
            run_id=run_id,
            strategy_brief=body.strategy_brief,
            run_config=run_config,
        )
        designer_config.target_passed = max(2, designer_config.target_passed)
    if request is not None:
        if request.mode == "automatic" and request.ambiguities:
            raise HTTPException(
                status_code=409,
                detail="automatic StrategyRequest cannot contain unresolved ambiguities; use staged mode",
            )
        intent = StrategyIntent.seal(request)
        run_config.direction = request.direction.value
        run_config.trigger_timeframes = [value.value for value in request.trigger_timeframes]
        run_config.context_timeframes = [value.value for value in request.context_timeframes]
        run_config.date_from = request.date_window.date_from.isoformat()
        run_config.date_to = request.date_window.date_to.isoformat()
        run_config.initial_capital = request.economics.initial_capital
        run_config.leverage = request.economics.leverage
        run_config.slippage_pct = request.economics.slippage_pct
        run_config.taker_fee = request.economics.taker_fee
        run_config.maker_fee = request.economics.maker_fee
        run_config.backtest_mode = request.execution_constraints.backtest_mode
        run_config.max_iterations = request.execution_constraints.max_iterations
        run_config.indicator_filters["modules"] = [value.value for value in request.allowed_modules]
        run_config.status = "staged" if request.mode == "staged" else "in_progress"
        body.use_nautilus = request.execution_constraints.use_nautilus

    if screening_milestone:
        from datetime import date
        from backend.generator.fresh_window import split_design_holdout_window
        try:
            design, holdout = split_design_holdout_window(
                date.fromisoformat(run_config.date_from), date.fromisoformat(run_config.date_to))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        run_config.design_window = {"date_from": design[0].isoformat(), "date_to": design[1].isoformat()}
        run_config.holdout_window = {"date_from": holdout[0].isoformat(), "date_to": holdout[1].isoformat()}
        run_config.date_from = run_config.design_window["date_from"]
        run_config.date_to = run_config.design_window["date_to"]
        if supplied_request is None or prior is None:
            from backend.backtest.indicator_availability import merge_generator_family_exclusions
            feed_exclusions = await asyncio.to_thread(
                _feed_exclusions, getattr(engine, 'data_dir', 'data'),
                run_config.date_from, run_config.date_to)
            exclusions = merge_generator_family_exclusions(feed_exclusions, run_config.indicator_filters)
            await asyncio.to_thread(_ensure_holdout_oi_or_400, run_config.holdout_window)
        try:
            _validate_activity_window(run_config.date_from, run_config.date_to,
                                      body.run_config.screening_gates,
                                      int(body.run_config.fitness_targets.get("min_trades", 10)))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Inyectar target_passed en fitness_targets para persistencia
    if run_config.fitness_targets is None:
        run_config.fitness_targets = {}
    run_config.fitness_targets["target_passed"] = designer_config.target_passed

    # Validate Nautilus venv BEFORE any DB write — raises HTTP 400 if missing.
    # venv isolation from backend_nautilus is mandatory.
    if intent is None or intent.mode == "automatic":
        _get_nautilus_venv_python()
        # Content loading can take minutes; retain the admission lock while it runs off-loop.
        await asyncio.to_thread(
            _ensure_nautilus_cache_coverage_or_400,
            run_config.date_from,
            run_config.date_to,
            imbalance_warmup_days=run_config.imbalance_warmup_days,
        )

    # Validar antes de persistir
    errors = run_config.validate()
    if errors:
        raise HTTPException(status_code=400, detail="; ".join(errors))

    # Preconstruir catalog_snapshot desde el runtime ANTES de persistir el run.
    # El worker subprocess no tiene acceso al IndicatorRegistry live del backend,
    # así que debe arrancar con el snapshot ya embebido en DB.
    _t_catalog = time.perf_counter()
    try:
        legacy_no_exclusions = False
        if supplied_request is not None and prior is not None:
            existing_config = await storage.get_llm_run_config(prior[0])
            snapshot = getattr(existing_config, 'catalog_snapshot', None)
            legacy_no_exclusions = isinstance(snapshot, dict) and 'excluded_families' not in snapshot
        excluded = await asyncio.to_thread(_populate_runtime_catalog, run_config, engine, body.use_nautilus,
                                           legacy_no_exclusions=legacy_no_exclusions,
                                           fixed_exclusions=(exclusions if screening_milestone and
                                                             (supplied_request is None or prior is None) else None))
        from backend.backtest.indicator_availability import generator_feed_family_matches
    except Exception as exc:
        logger.error("No se pudo construir catalog_snapshot runtime para LLM run: %s", exc)
        raise HTTPException(
            status_code=500,
            detail=(
                "No se pudo construir el catálogo de indicadores para el worker LLM. "
                f"Detalle: {exc}"
            ),
        )

    archetypes = run_config.enabled_archetypes
    check_archetype = bool(archetypes and set(archetypes) == {'positioning_squeeze_continuation'})
    if run_config.composition is not None or check_archetype:
        from backend.generator.llm_designer.prompt_builder import PromptBuilder
        try:
            builder = PromptBuilder(run_config, designer_config, use_nautilus=body.use_nautilus, strategy_intent=intent)
            problems = _composition_problems(run_config, builder)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if problems:
            raise HTTPException(status_code=400, detail='; '.join(p['message_es'] for p in problems))

    if supplied_request is not None and prior is not None and getattr(existing_config, "execution", None) != run_config.execution:
        raise HTTPException(status_code=409, detail="Generator request execution differs from the original run")

    # A staged retry will launch the persisted configuration, not the new body.
    # Check its rules against the newly constructed catalog before any DB write.
    if supplied_request is not None and prior is not None:
        persisted_composition = getattr(existing_config, 'composition', None)
        if existing_config.status in ('staged', 'error') and isinstance(persisted_composition, dict):
            from copy import copy
            from backend.generator.llm_designer.prompt_builder import PromptBuilder
            retry_config = copy(existing_config)
            retry_config.catalog_snapshot = run_config.catalog_snapshot
            try:
                builder = PromptBuilder(retry_config, designer_config, use_nautilus=body.use_nautilus, strategy_intent=intent)
                problems = _composition_problems(retry_config, builder)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if problems:
                raise HTTPException(status_code=400, detail='; '.join(p['message_es'] for p in problems))

    logger.info("[llm_run timing] catalog_snapshot build: %.1fs", time.perf_counter() - _t_catalog)

    async def admission_guard():
        if http_request is not None and await http_request.is_disconnected():
            raise HTTPException(status_code=499, detail="Client disconnected before admission")

    await admission_guard()

    async def guarded_admission(method, *args, **kwargs):
        from backend.generator.storage import admission_guard_context
        token = admission_guard_context.set(admission_guard)
        try:
            return await method(*args, **kwargs)
        finally:
            admission_guard_context.reset(token)

    # Persistir el run en DB — incluye config_json con designer embebido
    from backend.generator.fitness import effective_llm_fitness_targets
    effective_targets = effective_llm_fitness_targets(run_config.fitness_targets)
    _t_db = time.perf_counter()
    try:
        # Enriquecer config_json con la config del designer para que el worker pueda reconstruirla
        designer_dict = {
            "provider": designer_config.provider,
            "model": designer_config.model,
            "temperature": designer_config.temperature,
            # M-4: sin esto el override manual de temperatura se perdía en el
            # subprocess (el worker reconstruía DesignerConfig con el default).
            "temperature_override": designer_config.temperature_override,
            "max_tokens": designer_config.max_tokens,
            "response_format": designer_config.response_format,
            "target_passed": designer_config.target_passed,
            "max_budget_usd": designer_config.max_budget_usd,
            "max_failures": designer_config.max_failures,
            "patience": designer_config.patience,
            "dry_run": designer_config.dry_run,
            "context_window_budget": designer_config.context_window_budget,
            "max_context_turns": designer_config.max_context_turns,
        }
        # Preserve pre-fallback request admission hashes for the default.
        if designer_config.provider_fallback != 'openai':
            designer_dict['provider_fallback'] = designer_config.provider_fallback
        if 'planner_mode' in body.designer.model_fields_set:
            designer_dict['planner_mode'] = designer_config.planner_mode
        if 'critic_mode' in body.designer.model_fields_set:
            designer_dict['critic_mode'] = designer_config.critic_mode
        if getattr(body, 'generator_features', None) is not None:
            from dataclasses import asdict
            designer_dict['features'] = asdict(designer_config.features)
        if intent is not None:
            admission = (
                storage.admit_screening_milestone
                if screening_milestone
                else storage.admit_request_aware_llm_run
            )
            admission_kwargs = {}
            if legacy_request is not None and prior is not None:
                # Rebuild the historical mode as well, including current
                # coverage exclusions, so admission detects catalog drift.
                from copy import deepcopy
                legacy_config = deepcopy(run_config)
                legacy_config.backtest_mode = "fast"
                legacy_catalog = build_allowed_catalog_from_registry(
                    registry=getattr(engine, "_indicator_registry", None),
                    modules=list(legacy_config.indicator_filters.get("modules", ["orderflow", "general"])),
                    backtest_mode="fast", use_nautilus=body.use_nautilus,
                    has_liquidation_data="liquidations" not in excluded,
                )
                legacy_config.catalog_snapshot["allowed_catalog"] = {
                    mod: [{key: ind[key] for key in ("name", "module", "type", "description")}
                          for ind in indicators if not any(generator_feed_family_matches(family, ind["name"]) for family in excluded)]
                    for mod, indicators in legacy_catalog.items()
                }
                legacy_config.catalog_snapshot["backtest_mode"] = "fast"
                admission_kwargs = {"legacy_request": legacy_request, "legacy_run_config": legacy_config}
            admitted_run_id, request_id, created = await guarded_admission(
                admission, run_config, intent, {"designer": designer_dict, "use_nautilus": body.use_nautilus},
                **admission_kwargs,
            )
            if created:
                # Derived from fitness_targets (already hashed): merged after admission so
                # the admission hash, and retries of earlier requests, stay unchanged.
                try:
                    await storage.merge_run_config_json(
                        admitted_run_id, {"effective_fitness_targets": effective_targets})
                except Exception as exc:
                    logger.warning("No se pudo embeber effective_fitness_targets en config_json: %s", exc)
            if not created:
                existing = await storage.get_llm_run_config(admitted_run_id)
                resumable = existing.status in ("staged", "error")
                unresolved = intent.mode == "staged" and bool(intent.ambiguities)
                if not resumable or unresolved:
                    return {
                        "run_id": admitted_run_id, "request_id": request_id,
                        "status": existing.status,
                        "run_type": _idempotent_run_type(
                            screening_milestone=screening_milestone
                        ),
                        "idempotent_replay": True,
                    }
                # A staged reservation has intentionally not been preflighted yet.
                # Keep its durable status unchanged until every external launch
                # prerequisite succeeds; otherwise a recoverable HTTP 400 would
                # strand the run as in_progress without a worker.
                _get_nautilus_venv_python()
                if getattr(existing, "holdout_window", None):
                    await asyncio.to_thread(_ensure_holdout_oi_or_400, existing.holdout_window)
                await asyncio.to_thread(
                    _ensure_nautilus_cache_coverage_or_400,
                    run_config.date_from,
                    run_config.date_to,
                    imbalance_warmup_days=run_config.imbalance_warmup_days,
                )
                if http_request is not None and await http_request.is_disconnected():
                    raise HTTPException(status_code=499, detail="Client disconnected before admission")
                if not screening_milestone:
                    milestone = await storage.get_milestone(admitted_run_id)
                    if milestone is not None and not await asyncio.to_thread(_fidelity_gate_ready):
                        raise HTTPException(status_code=400, detail=_FIDELITY_NOT_READY)
                if not await guarded_admission(storage.prepare_request_run_retry, admitted_run_id):
                    raise RuntimeError("request-aware run is no longer resumable")
                run_id = admitted_run_id
                run_config = existing
        else:
            await guarded_admission(storage.save_llm_run, run_config)
            try:
                await storage.merge_run_config_json(run_id, {
                    "designer": designer_dict,
                    "use_nautilus": body.use_nautilus,
                    "effective_fitness_targets": effective_targets,
                })
            except Exception as exc:
                if getattr(body, 'generator_features', None) is not None or 'planner_mode' in body.designer.model_fields_set:
                    raise HTTPException(status_code=500, detail="No se pudieron persistir generator_features o planner_mode") from exc
                logger.warning("No se pudo embeber designer_dict/effective_fitness_targets en config_json: %s", exc)
    except StrategyIntentConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except HTTPException:
        # Preserve structured preflight errors (notably cache/venv HTTP 400)
        # instead of converting them to an unrelated internal-server error.
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("Error creando LLM run en DB: %s", exc)
        raise HTTPException(status_code=500, detail=f"Error interno al crear run: {exc}")

    logger.info("[llm_run timing] DB staging (save_llm_run + merge_config): %.1fs", time.perf_counter() - _t_db)

    if intent is not None and intent.mode == "staged" and created:
        return {
            "run_id": run_id,
            "request_id": intent.request_id,
            "status": "staged",
            "run_type": _idempotent_run_type(
                screening_milestone=screening_milestone
            ),
            "idempotent_replay": False,
        }
    # ── Lanzar worker en subprocess separado ──────────────────────────────────
    db_path = storage._db._path
    data_dir = getattr(engine, "data_dir", "data")

    cmd = [
        sys.executable, "-m", "backend.generator.worker",
        run_id,
        "--db-path", db_path,
        "--data-dir", data_dir,
    ]
    if not screening_milestone:
        worker_nonce = uuid.uuid4().hex
        try:
            await storage.record_worker_launch(run_id, worker_nonce)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        cmd.extend(['--worker-nonce', worker_nonce])

    # Redirigir stdout/stderr del worker a un archivo de log dedicado.
    # Esto evita que los logs del backtest/LLM contaminen la consola del backend.
    logs_dir = _resolve_llm_logs_root()
    os.makedirs(logs_dir, exist_ok=True)
    worker_log_path = os.path.join(logs_dir, f"llm_worker_{run_id}.log")

    try:
        worker_log_fh = open(worker_log_path, "w", encoding="utf-8", buffering=1)  # line-buffered
    except OSError as exc:
        logger.warning("No se pudo abrir log file para worker %s: %s — usando herencia", run_id, exc)
        worker_log_fh = None

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=os.getcwd(),
            stdout=worker_log_fh if worker_log_fh is not None else subprocess.DEVNULL,
            stderr=worker_log_fh if worker_log_fh is not None else subprocess.DEVNULL,
        )
        # Cerrar el file handle en el proceso padre — el hijo ya heredó los FDs
        if worker_log_fh is not None:
            worker_log_fh.close()
    except Exception as exc:
        if worker_log_fh is not None:
            try:
                worker_log_fh.close()
            except Exception:
                pass
        logger.error("Error lanzando worker subprocess: %s", exc)
        await storage.mark_run_error(
            run_id, f"LLM worker subprocess launch failed: {exc}"
        )
        raise HTTPException(status_code=500, detail=f"Error al lanzar worker: {exc}")

    _current_run_id = run_id
    _current_process = proc

    # Task ligera que espera la salida del proceso y limpia el estado global
    async def _watch_subprocess() -> None:
        global _current_run_id, _current_task, _current_process
        loop = asyncio.get_event_loop()
        try:
            ret = await wait_for_generator_worker(proc)
            if screening_milestone:
                await run_milestone_recovery_pass(owner=f"worker-watch:{run_id}")
            logger.info("Worker subprocess terminó — run_id=%s returncode=%s", run_id, ret)
            if _ws_manager:
                try:
                    # Leer estado final desde DB y notificar por WS
                    if _storage is not None:
                        try:
                            rc = await _storage.get_llm_run_config(run_id)
                            _ws_manager.send_generator_progress({
                                "run_id": run_id,
                                "status": rc.status,
                                "run_type": _idempotent_run_type(
                                    screening_milestone=screening_milestone
                                ),
                                "passed": rc.passed_count,
                                "failed": rc.failed_count,
                                "best_fitness": rc.best_fitness,
                                "stop_reason": rc.stop_reason,
                            })
                        except Exception:
                            pass
                except Exception:
                    pass
        except Exception as exc:
            logger.error("Error en watcher subprocess: %s", exc)
        finally:
            if _current_run_id == run_id:
                _current_run_id = None
                _current_task = None
                _current_process = None

    # _current_task = tarea asyncio WATCHER liviana (no hace el trabajo pesado).
    # Solo espera a que el subprocess `_current_process` termine y limpia el estado
    # global (_current_run_id, _current_task, _current_process → None).
    # El trabajo real (generación LLM + backtest) corre en el subprocess
    # `backend.generator.worker` lanzado arriba via subprocess.Popen.
    task = asyncio.create_task(_watch_subprocess(), name=f"watch-llm-{run_id}")
    _current_task = task

    logger.info(
        "LLM run %s lanzado en subprocess PID=%s — logs en %s",
        run_id, proc.pid, worker_log_path,
    )

    return {
        "run_id": run_id,
        **({"request_id": intent.request_id} if intent is not None else {}),
        "status": "started",
        "run_type": "milestone" if screening_milestone else "llm",
        "milestone_state": "GENERATING" if screening_milestone else None,
        "max_iterations": run_config.max_iterations,
        "direction": run_config.direction,
        "backtest_mode": run_config.backtest_mode,
        "subprocess_pid": proc.pid,
    }


def _total_iteration_cost(iterations: list[dict]) -> float | None:
    """Return a total only when every distinct iteration is fully priced."""
    unique = {item["id"]: item for item in iterations}
    if not unique:
        return None
    costs = []
    for item in unique.values():
        cost = item.get("cost_usd")
        if not isinstance(cost, (int, float)) or not math.isfinite(cost):
            return None
        audit = item.get("llm_audit_json")
        if isinstance(audit, str):
            try:
                audit = json.loads(audit)
            except (ValueError, TypeError):
                audit = None
        if isinstance(audit, dict):
            timeouts = audit.get("unpriced_repair_timeouts")
            if type(timeouts) is int and timeouts > 0:
                return None
        costs.append(cost)
    return sum(costs)


@router.get("/llm/milestones/{run_id}")
async def get_screening_milestone(run_id: str) -> dict:
    from backend.generator.mechanism_diversity import measure_mechanism_diversity

    storage = _get_storage()
    milestone = await storage.get_milestone(run_id)
    if milestone is None:
        raise HTTPException(status_code=404, detail="screening milestone not found")
    config = await storage.get_run_config_dict(run_id)
    valid_config = isinstance(config, dict)
    config = config if valid_config else {}
    designer = config.get("designer") if isinstance(config.get("designer"), dict) else {}
    max_iterations = None
    if valid_config:
        try:
            run_config = await storage.get_llm_run_config(run_id)
            max_iterations = run_config.max_iterations
        except KeyError:
            pass
    iterations = await storage.get_run_iterations(run_id)
    shortlist = await storage.get_shortlist(run_id)
    attempts = await storage.get_validation_attempts(run_id)
    candidate = await storage.get_validated_candidate(run_id)
    validated_strategy_id = int(candidate["strategy_id"]) if candidate is not None else None
    projected_shortlist = []
    for item in shortlist:
        projected = dict(item)
        strategy = await storage.get_strategy_detail(int(item["strategy_id"])) or {}
        strategy = _sanitize_inf_metrics(strategy)
        for field in ("direction", "profit_factor", "win_rate", "max_drawdown_pct", "total_trades", "fitness_score"):
            projected[field] = strategy.get(field)
        ranked = [a for a in attempts if a.get("rank") == item["rank"]]
        if ranked and all(type(a.get("attempt_no")) is int for a in ranked):
            attempt = max(ranked, key=lambda a: a["attempt_no"])
        else:
            attempt = ranked[-1] if ranked else None
        identity_ok = bool(attempt) and all(
            attempt.get(key) is None or attempt[key] == expected
            for key, expected in (("strategy_id", item["strategy_id"]), ("run_id", run_id))
        ) and (item.get("run_id") is None or item["run_id"] == run_id)
        receipt = attempt.get("receipt") if identity_ok and attempt.get("status") in ("ACCEPTED", "REJECTED") else None
        metrics = {}
        invalid_fresh_result = (isinstance(receipt, dict)
            and receipt.get("error") == "ArtifactVerificationError"
            and receipt.get("message") == "fresh result is not VALIDATED")
        if isinstance(receipt, dict) and not invalid_fresh_result:
            direct = receipt.get("metrics")
            verified = receipt.get("verified_receipt")
            nested = verified.get("metrics") if isinstance(verified, dict) else None
            source = verified if "verified_receipt" in receipt else receipt
            bound = "expected_binding" in attempt or (isinstance(source, dict) and "expected_binding_sha256" in source)
            binding_ok = not bound
            if bound:
                from backend_nautilus.api.fresh_run_artifacts import _json_hash
                from backend.generator.screening_priority import canonical_yaml_sha256
                binding = attempt.get("expected_binding")
                try:
                    yaml_hash = binding.get("yaml_sha256") if isinstance(binding, dict) else None
                    yaml_content = strategy.get("yaml_content")
                    binding_ok = (isinstance(source, dict) and isinstance(yaml_hash, str)
                        and all(key not in binding or binding[key] == expected
                                for key, expected in (("run_id", run_id), ("strategy_id", item["strategy_id"])))
                        and (attempt.get("dispatch_id") is None or (
                            binding.get("dispatch_id") == attempt["dispatch_id"]
                            and binding.get("run_id") == run_id
                            and binding.get("strategy_id") == item["strategy_id"]))
                        and yaml_hash == item.get("yaml_sha256")
                        and (yaml_content is None or canonical_yaml_sha256(yaml_content) == yaml_hash)
                        and source.get("expected_binding_sha256") == _json_hash(binding)
                        and source.get("receipt_sha256") == _json_hash(
                            {key: value for key, value in source.items() if key != "receipt_sha256"}))
                except (TypeError, ValueError, yaml.YAMLError):
                    binding_ok = False
            if binding_ok and "verified_receipt" in receipt:
                if isinstance(nested, dict) and ("metrics" not in receipt or direct == nested):
                    metrics = nested
            elif binding_ok and "verified_receipt" not in receipt and isinstance(direct, dict):
                metrics = direct
        # Only expose fields consumed by this DTO; receipt content is untrusted.
        clean_metrics = {}
        for key in ("profit_factor", "profit_factor_haircut"):
            if key in metrics:
                value = metrics[key]
                if value == "Infinity":
                    clean_metrics[key] = value
                elif type(value) in (int, float) and not math.isnan(value) and value >= 0:
                    clean_metrics[key] = _coerce_metric_scalar(value)
                elif key == "profit_factor_haircut":
                    # Presence of an invalid haircut must not fall back to raw PF.
                    clean_metrics[key] = None
        trades = metrics.get("total_trades")
        if type(trades) is int and trades >= 0:
            clean_metrics["total_trades"] = trades
        metrics = clean_metrics
        pf = metrics.get("profit_factor_haircut", metrics.get("profit_factor"))
        trades = metrics.get("total_trades")
        projected["replay_pf"] = pf if pf == "Infinity" or (type(pf) in (int, float) and math.isfinite(pf)) else None
        projected["replay_trades"] = trades if type(trades) is int and trades >= 0 else None
        projected["replay_metrics"] = metrics
        projected["replay_status"] = attempt.get("status") if identity_ok else None
        reason = None
        if isinstance(receipt, dict) and attempt.get("status") == "REJECTED":
            if receipt.get("error"):
                if (receipt.get("accepted") is False
                        and receipt.get("error") == "ArtifactVerificationError"
                        and receipt.get("message") == "fresh result is not VALIDATED"
                        and not receipt.get("reason")):
                    reason = "El resultado fresco no está VALIDATED."
                else:
                    reason = "No se pudo verificar el Replay fresco."
            else:
                reason = receipt.get("reason")
        projected["replay_reason"] = reason
        projected["id"] = int(item["strategy_id"])
        projected["canonical_yaml_sha256"] = item["yaml_sha256"]
        projected["result_class"] = (
            "VALIDATED"
            if validated_strategy_id == int(item["strategy_id"])
            else "SCREENING"
        )
        projected_shortlist.append(projected)
    if candidate is not None:
        selected = next(
            (
                item
                for item in projected_shortlist
                if int(item["strategy_id"]) == validated_strategy_id
            ),
            None,
        )
        if selected is not None:
            candidate = {
                **candidate,
                "strategy_name": selected["strategy_name"],
                "canonical_yaml_sha256": selected["canonical_yaml_sha256"],
            }
    def window(name: str) -> dict | None:
        value = config.get(name)
        if not isinstance(value, dict) or not value.get("date_from") or not value.get("date_to"):
            return None
        return {"from": value["date_from"], "to": value["date_to"]}

    return {
        **milestone,
        **({"execution": config["execution"]} if config.get("execution") else {}),
        "design_window": window("design_window"),
        "holdout_window": window("holdout_window"),
        "terminal_reason": milestone.get("terminal_reason") if milestone.get("state") in ("VALIDATED", "COMPLETED_NO_VALIDATED_CANDIDATE", "FAILED") else None,
        "provider": designer.get("provider"),
        "model": designer.get("model"),
        "max_iterations": max_iterations,
        "total_cost_usd": _total_iteration_cost(iterations),
        "mechanism_diversity": measure_mechanism_diversity(iterations),
        "shortlist": projected_shortlist,
        "attempts": attempts,
        "candidate": candidate,
        "downstream_calls": 0,
    }


@router.get("/llm/milestones/{run_id}/validated-export")
async def get_validated_candidate_export(run_id: str) -> dict:
    """Read-only, content-bound handoff; this endpoint performs no downstream action."""
    from backend.generator.storage import ValidatedCandidateExportError

    try:
        value = await _get_storage().get_validated_candidate_export(run_id)
    except ValidatedCandidateExportError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if value is None:
        raise HTTPException(status_code=404, detail="validated candidate not found")
    return value | {"downstream_calls": 0}


@router.post("/llm/milestones/{run_id}/actions/{action}")
async def reject_milestone_downstream_action(run_id: str, action: str) -> dict:
    from backend.generator.milestone_coordinator import (
        DownstreamTransitionRejected,
        MilestoneCoordinator,
    )

    coordinator = MilestoneCoordinator(_get_storage(), launcher=None, verifier=None)
    try:
        await coordinator.reject_downstream_transition(run_id, action)
    except DownstreamTransitionRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    raise HTTPException(status_code=400, detail="unknown milestone action")


@router.post("/llm/runs/{run_id}/stop")
async def stop_llm_run(run_id: str) -> dict:
    """Solicita parar el run LLM en curso.

    Para subprocess: escribe stop_requested=1 en DB (el worker lo detecta
    en el próximo ciclo de sondeo, ~5s). Funciona aunque el backend haya
    sido reiniciado desde que el worker arrancó (no depende de _current_run_id).

    Flujo:
      1. Escribir stop_requested=1 en DB — el worker subprocess lo lee.
      2. Si el run coincide con _current_process activo, también señalizar
         el engine en memoria como fallback.
      3. Si el run_id no existe en DB, devolver 404.
    """
    storage = _get_storage()

    # Verificar que el run existe en DB (fuente de verdad)
    try:
        run_row = await storage.get_run_detail(run_id)
    except Exception:
        run_row = None

    if run_row is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' no encontrado")

    db_status = run_row.get("status", "")
    if db_status in TERMINAL_RUN_STATUSES:
        return {"status": "already_terminal", "run_id": run_id, "db_status": db_status}

    # Señalizar vía DB (para el worker subprocess — funciona aunque backend se reinició)
    try:
        await storage.request_llm_stop(run_id)
    except Exception as exc:
        logger.warning("Error escribiendo stop_requested en DB: %s", exc)

    # También señalizar el engine en memoria si el run activo coincide
    if _current_run_id == run_id and _engine is not None:
        try:
            _engine.request_stop()
        except Exception:
            pass

    return {"status": "stop_requested", "run_id": run_id}


async def _ensure_resumable_composition(storage, run_id: str) -> None:
    from backend.generator.llm_designer.composition import CompositionRules

    run = await storage.get_llm_run_config(run_id)
    if run is not None and run.composition is not None:
        try:
            CompositionRules.from_dict(run.composition)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _recovered_control(run_id: str, action: str) -> dict | None:
    if _current_run_id is not None:
        return None
    from backend.generator.run_recovery import reconcile_classic
    storage = _get_storage()
    for candidate, liveness in await reconcile_classic(storage):
        if candidate == run_id:
            if liveness != 'alive':
                raise HTTPException(status_code=409, detail=f"Worker de {run_id} tiene identidad o estado desconocido")
            if action == 'pause':
                await storage.request_llm_pause(run_id)
                return {'status': 'pause_requested', 'run_id': run_id}
            await _ensure_resumable_composition(storage, run_id)
            await storage.request_llm_resume(run_id)
            return {'status': 'resumed', 'run_id': run_id}
    return None


@router.post("/llm/runs/{run_id}/pause")
async def pause_llm_run(run_id: str) -> dict:
    """Solicita pausar el run LLM en curso entre iteraciones.

    Para subprocess: escribe pause_requested=1 en DB (el worker lo detecta
    en el próximo ciclo del watcher, ~5s). La iteración actual termina antes
    de que el loop se congele.
    """
    recovered = await _recovered_control(run_id, 'pause')
    if recovered is not None:
        return recovered
    if _current_run_id is None:
        raise HTTPException(status_code=404, detail="No hay ningún run LLM en curso")

    if run_id != _current_run_id:
        raise HTTPException(
            status_code=400,
            detail=f"run_id '{run_id}' no coincide con el run activo '{_current_run_id}'",
        )

    # Señalizar vía DB (para el worker subprocess)
    storage = _get_storage()
    try:
        await storage.request_llm_pause(run_id)
    except Exception as exc:
        logger.warning("Error escribiendo pause_requested en DB: %s", exc)

    # También señalizar el engine en memoria (por si el run corre in-process)
    if _engine is not None:
        try:
            _engine.request_pause()
        except Exception:
            pass

    return {"status": "pause_requested", "run_id": run_id}


@router.post("/llm/runs/{run_id}/resume")
async def resume_llm_run(run_id: str) -> dict:
    """Reanuda un run LLM pausado.

    Para subprocess: escribe pause_requested=0 en DB. El worker detecta
    el cambio en el próximo ciclo (~5s) y llama engine.request_resume().
    """
    recovered = await _recovered_control(run_id, 'resume')
    if recovered is not None:
        return recovered
    if _current_run_id is None:
        raise HTTPException(status_code=404, detail="No hay ningún run LLM en curso")

    if run_id != _current_run_id:
        raise HTTPException(
            status_code=400,
            detail=f"run_id '{run_id}' no coincide con el run activo '{_current_run_id}'",
        )

    # Señalizar vía DB (para el worker subprocess)
    storage = _get_storage()
    await _ensure_resumable_composition(storage, run_id)
    try:
        await storage.request_llm_resume(run_id)
    except Exception as exc:
        logger.warning("Error escribiendo pause_requested=0 en DB: %s", exc)

    # También señalizar el engine en memoria (por si el run corre in-process)
    if _engine is not None:
        try:
            _engine.request_resume()
        except Exception:
            pass

    return {"status": "resumed", "run_id": run_id}


@router.get("/llm/runs/{run_id}/status")
async def llm_run_status(run_id: str) -> dict:
    """Estado del run LLM: si está activo retorna progreso en vivo, si no lee DB.

    En modo subprocess, el engine en memoria no tiene progreso del run — la fuente
    de verdad es siempre la DB (actualizada directamente por el worker).
    """
    # Modo subprocess activo para este run_id — ir directo a DB
    if _current_run_id == run_id and _current_process is not None:
        storage = _get_storage()
        try:
            run_config = await storage.get_llm_run_config(run_id)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"Run LLM '{run_id}' no encontrado")
        ft = run_config.fitness_targets or {}
        target_passed = ft.get("target_passed")
        proc_alive = _current_process.poll() is None
        control_flags = await storage.get_llm_control_flags(run_id)
        config = await storage.get_run_config_dict(run_id)
        iteration_stats = config.get('iteration_stats', {}) if isinstance(config, dict) else {}
        pause_requested = bool(control_flags.get("pause_requested"))
        return {
            "run_id": run_id,
            **({"execution": config["execution"]} if isinstance(config, dict) and config.get("execution") else {}),
            **({'design_window': run_config.design_window, 'holdout_window': run_config.holdout_window} if run_config.holdout_window is not None else {}),
            "status": "paused" if proc_alive and pause_requested else (run_config.status if not proc_alive else "in_progress"),
            "run_type": "llm",
            "max_iterations": run_config.max_iterations,
            "target_passed": target_passed,
            "passed_count": run_config.passed_count,
            "failed_count": run_config.failed_count,
            "duplicate_count": iteration_stats.get('duplicate_count', 0),
            "other_count": iteration_stats.get('other_count', 0),
            "best_fitness": run_config.best_fitness,
            "stop_reason": getattr(run_config, "stop_reason", None),
            "subprocess_alive": proc_alive,
            "pause_requested": pause_requested,
            "stop_requested": bool(control_flags.get("stop_requested")),
        }

    # Modo in-process (legado / combinator runs): leer del engine en memoria
    if _current_run_id == run_id and _engine is not None and _current_process is None:
        progress = getattr(_engine, "_current_run", None)
        if progress is not None:
            # Leer max_iterations y target_passed desde el iterator activo
            active_iterator = getattr(_engine, "_current_iterator", None)
            active_run_cfg = getattr(active_iterator, "_run", None) if active_iterator else None
            max_iters = getattr(active_run_cfg, "max_iterations", None) if active_run_cfg else None
            target_passed = None
            if active_run_cfg:
                ft = getattr(active_run_cfg, "fitness_targets", {}) or {}
                target_passed = ft.get("target_passed") or getattr(active_run_cfg, "target_passed", None)
            config = await _get_storage().get_run_config_dict(run_id)
            iteration_stats = config.get('iteration_stats', {}) if isinstance(config, dict) else {}
            return {
                "run_id": run_id,
                **({key: config[key] for key in ('design_window', 'holdout_window') if key in config}),
                "status": "running",
                "run_type": "llm",
                "max_iterations": max_iters,
                "target_passed": target_passed,
                "duplicate_count": iteration_stats.get('duplicate_count', 0),
                "other_count": iteration_stats.get('other_count', 0),
                "progress": progress.to_dict() if hasattr(progress, "to_dict") else progress,
            }

    # Reconcile persisted classic state before reading after a restart.
    storage = _get_storage()
    from backend.generator.run_recovery import reconcile_classic
    recovered = dict(await reconcile_classic(storage)) if _current_run_id is None else {}
    try:
        run_config = await storage.get_llm_run_config(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Run LLM '{run_id}' no encontrado")

    # Extraer target_passed desde fitness_targets o config legacy
    ft = run_config.fitness_targets or {}
    target_passed = ft.get("target_passed")
    config = await storage.get_run_config_dict(run_id)
    iteration_stats = config.get('iteration_stats', {}) if isinstance(config, dict) else {}

    return {
        "run_id": run_id,
        **({"execution": config["execution"]} if isinstance(config, dict) and config.get("execution") else {}),
        **({'design_window': run_config.design_window, 'holdout_window': run_config.holdout_window} if run_config.holdout_window is not None else {}),
        "status": run_config.status,
        "run_type": "llm",
        "max_iterations": run_config.max_iterations,
        "target_passed": target_passed,
        "passed_count": run_config.passed_count,
        "failed_count": run_config.failed_count,
        "duplicate_count": iteration_stats.get('duplicate_count', 0),
        "other_count": iteration_stats.get('other_count', 0),
        "best_fitness": run_config.best_fitness,
        "stop_reason": getattr(run_config, "stop_reason", None),
        **({'worker_liveness': recovered[run_id]} if run_id in recovered else {}),
    }


@router.get("/llm/runs/{run_id}/transcript")
async def llm_run_transcript(run_id: str, iteration: int | None = Query(default=None, ge=1)) -> list[dict]:
    """Lee la conversación comprimida sin bloquear el event loop."""
    from backend.generator.llm_designer.transcript import read_transcript
    try:
        return await asyncio.to_thread(read_transcript, _resolve_llm_logs_root(), run_id, iteration)
    except ValueError:
        raise HTTPException(status_code=400, detail='Invalid run_id') from None
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail='Transcript not found') from None


@router.get("/llm/runs/{run_id}/archive")
async def llm_run_archive(run_id: str) -> dict:
    """Proyección de sólo lectura; Replay nunca participa en la selección."""
    from backend.generator.llm_designer.diversity import build_archive
    storage = _get_storage()
    if await storage.get_run_detail(run_id) is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' no encontrado")
    rows = await storage.get_run_iterations(run_id)
    attempts = await storage.get_validation_attempts(run_id)
    return build_archive(run_id, rows, attempts)


@router.get("/llm/runs/{run_id}/iterations")
async def llm_run_iterations(
    run_id: str,
    only_passed: bool = Query(default=False),
) -> list[dict]:
    """Lista las iteraciones de un run LLM desde llm_iterations."""
    storage = _get_storage()

    # Verificar que el run existe
    detail = await storage.get_run_detail(run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' no encontrado")

    # FIX 1a: sanitize non-finite profit_factor/sortino (top-level + fitness_json /
    # fitness_breakdown_json blobs) to a finite sentinel so the UI renders "∞" green
    # instead of null/red — same helper/sentinel as the strategies endpoints.
    from backend.generator.llm_designer.hypothesis import read_hypothesis_card
    from backend.generator.llm_designer.hypothesis_critic import read_critic_issues, read_critic_yaml_binding

    config = await storage.get_run_config_dict(run_id)
    planner_enabled = _run_feature_enabled(config, 'hypothesis_planner_v1')
    critic_enabled = _run_feature_enabled(config, 'hypothesis_critic_v1')
    iterations = await storage.get_run_iterations(run_id, only_passed=only_passed)
    result = []
    for iteration in iterations:
        row = dict(iteration)
        row.pop('strategy_yaml_content', None)  # Internal archive binding, not a second API YAML copy.
        audit_json = row.pop('llm_audit_json', '')
        try:
            audit = json.loads(audit_json or '{}')
        except (TypeError, ValueError):
            audit = {}
        if isinstance(audit, dict):
            row['niche'] = audit.get('niche_v1')
            row['catalog_coverage'] = audit.get('catalog_coverage_v1')
            row['niche_coverage'] = audit.get('niche_coverage_v1')
            row['novelty'] = audit.get('novelty_v1')
            timeouts = audit.get('unpriced_repair_timeouts')
            if type(timeouts) is int and timeouts > 0:
                row['unpriced_repair_timeouts'] = timeouts
        if planner_enabled:
            row['hypothesis_card'] = read_hypothesis_card(audit_json)
        if critic_enabled:
            critic_issues = read_critic_issues(audit_json)
            if critic_issues is not None:
                row['critic_issues'] = critic_issues
            binding = read_critic_yaml_binding(audit_json)
            if binding is not None:
                # Indica si los findings aplican a los bytes YAML guardados (no es aprobación).
                row['critic_yaml_binding'] = binding
        result.append(_sanitize_inf_metrics(row))
    return result


@router.get("/llm/runs/{run_id}/funnel")
async def llm_run_funnel(run_id: str) -> dict:
    """Embudo por etapa (respuesta, parse, validación, backtest, Cribado) de un run LLM.

    Solo lectura: se calcula desde las iteraciones persistidas.
    """
    from backend.generator.rejection_funnel import build_rejection_funnel

    storage = _get_storage()
    detail = await storage.get_run_detail(run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' no encontrado")
    return build_rejection_funnel(await storage.get_run_iterations(run_id))


@router.get("/llm/runs/{run_id}/top")
async def llm_run_top(
    run_id: str,
    limit: int = Query(default=5, ge=1, le=50),
) -> list[dict]:
    """Retorna las top N estrategias aprobadas de un run LLM, ordenadas por fitness."""
    storage = _get_storage()

    detail = await storage.get_run_detail(run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' no encontrado")

    # FIX 1a: sanitize non-finite profit_factor/sortino (top-level + metrics blob) to a
    # finite sentinel so the UI renders "∞" green — same helper/sentinel as elsewhere.
    top = await storage.get_top_strategies(run_id, limit=limit)
    return [_sanitize_inf_metrics(s) for s in top]


@router.get("/llm/runs/active")
async def get_active_llm_run() -> dict:
    """Retorna el run LLM actualmente en ejecución (si existe).

    Fuente de verdad para rehydration del frontend tras F5 o cambio de tab.
    Solo retorna active=true cuando:
      - _current_run_id no es None
      - el run_id empieza con 'llm_' (es run_type='llm')
      - el proceso subprocess sigue vivo O el status en DB es in_progress

    Response: { active: bool, run_id: str | null, status: str | null }
    """
    # Reconcile classic workers before reporting idle; legacy identity is unknown.
    if _current_run_id is None:
        if _storage is not None and hasattr(_storage, 'get_recoverable_classic_runs'):
            from backend.generator.run_recovery import reconcile_classic
            unresolved = await reconcile_classic(_storage)
            if unresolved:
                run_id, liveness = unresolved[0]
                flags = await _storage.get_llm_control_flags(run_id)
                return {'active': liveness == 'alive', 'run_id': run_id,
                        'status': 'paused' if liveness == 'alive' and flags.get('pause_requested') else flags['status'],
                        'run_type': 'llm', 'worker_liveness': liveness}
        if _storage is not None:
            latest = await _storage.get_latest_milestone()
            if latest is not None:
                return {
                    "active": False,
                    "run_id": latest["run_id"],
                    "status": latest["state"],
                    "run_type": "milestone",
                    "milestone_state": latest["state"],
                }
        return {"active": False, "run_id": None, "status": None}
    if not _current_run_id.startswith("llm_"):
        return {"active": False, "run_id": None, "status": None}

    # Verificar proceso subprocess
    if _current_process is not None:
        ret = _current_process.poll()
        if ret is not None:
            # Proceso terminó pero el watcher aún no limpió el estado
            milestone = await _get_storage().get_milestone(_current_run_id)
            if milestone is not None:
                return {
                    "active": False,
                    "run_id": milestone["run_id"],
                    "status": milestone["state"],
                    "run_type": "milestone",
                    "milestone_state": milestone["state"],
                }
            return {"active": False, "run_id": _current_run_id, "status": "completed"}
        # Proceso sigue vivo
        try:
            control_flags = await _get_storage().get_llm_control_flags(_current_run_id)
            status = "paused" if bool(control_flags.get("pause_requested")) else "in_progress"
        except Exception:
            status = "in_progress"
        milestone = await _get_storage().get_milestone(_current_run_id)
        return {
            "active": True, "run_id": _current_run_id, "status": status,
            "run_type": "milestone" if milestone is not None else "llm",
        }

    # Fallback: verificar task asyncio (modo in-process legacy)
    task_alive = _current_task is not None and not _current_task.done()
    if not task_alive:
        return {"active": False, "run_id": None, "status": None}

    # Confirmar en DB que el status es in_progress
    if _storage is not None:
        try:
            run_config = await _storage.get_llm_run_config(_current_run_id)
            db_status = getattr(run_config, "status", "in_progress")
            if db_status not in ("in_progress", "running"):
                return {"active": False, "run_id": _current_run_id, "status": db_status}
        except Exception:
            pass  # Si no hay dato en DB aún, confiar en la task viva

    return {"active": True, "run_id": _current_run_id, "status": "in_progress"}


@router.get("/llm/runs")
async def list_llm_runs(limit: int = Query(default=20, ge=1, le=100)) -> list[dict]:
    """Lista los últimos N runs LLM (run_type='llm')."""
    from backend.generator.rejection_funnel import IN_PROGRESS

    storage = _get_storage()
    runs = await storage.list_runs_by_type(run_type="llm", limit=limit)
    for run in runs:
        run_id = run["run_id"]
        detail = await storage.get_run_detail(run_id) or {}
        config = await storage.get_run_config_dict(run_id)
        config = config if isinstance(config, dict) else {}
        designer = config.get("designer") if isinstance(config.get("designer"), dict) else {}
        strategies = detail.get("strategies") or []
        iterations = await storage.get_run_iterations(run_id)
        unique_iterations = {item["id"]: item for item in iterations}
        milestone = await storage.get_milestone(run_id)
        candidate = await storage.get_validated_candidate(run_id) if milestone else None
        state = milestone.get("state") if milestone else None
        run.update({
            **({"execution": config["execution"]} if config.get("execution") else {}),
            "provider": designer.get("provider") or next((s.get("llm_provider") for s in strategies if s.get("llm_provider")), None),
            "model": designer.get("model") or next((s.get("llm_model") for s in strategies if s.get("llm_model")), None),
            "lane": "milestone" if milestone else "classic",
            # Match storage's SQL NOT IN, including its exclusion of NULL outcomes.
            "iterations_completed": sum(item.get("outcome") is not None and item["outcome"] not in IN_PROGRESS for item in unique_iterations.values()),
            "max_iterations": detail.get("max_iterations"),
            "candidates_count": len(strategies),
            "validated_count": int(candidate is not None) if milestone else sum(s.get("result_class") == "VALIDATED" for s in strategies),
            "milestone_state": state,
            "terminal_reason": milestone.get("terminal_reason") if milestone and state in ("VALIDATED", "COMPLETED_NO_VALIDATED_CANDIDATE", "FAILED") else None,
            "total_cost_usd": _total_iteration_cost(iterations),
        })
    return runs


@router.get("/data-range")
async def get_data_range() -> dict:
    """Inspecciona data/btcusdt/aggTrades/ y retorna el rango de fechas disponible.

    Busca archivos con nombre YYYY-MM-DD.parquet o YYYY-MM-DD.csv.
    No requiere leer el contenido de los archivos — solo inspecciona los nombres.
    """
    import re
    from pathlib import Path

    agg_dir = Path("data/btcusdt/aggTrades")

    if not agg_dir.exists():
        return {"min_date": None, "max_date": None, "available_days": 0}

    date_pattern = re.compile(r"^(\d{4}-\d{2}-\d{2})\.(parquet|csv)$")
    dates: list[str] = []

    for f in agg_dir.iterdir():
        m = date_pattern.match(f.name)
        if m:
            dates.append(m.group(1))

    if not dates:
        return {"min_date": None, "max_date": None, "available_days": 0}

    dates.sort()
    return {
        "min_date": dates[0],
        "max_date": dates[-1],
        "available_days": len(dates),
    }


@router.post("/llm/runs/{run_id}/resolve-interrupted")
async def resolve_interrupted_classic(run_id: str) -> dict:
    """Resolución manual, nunca automática, de un owner clásico ambiguo."""
    from backend.generator.run_recovery import probe_worker
    async with _llm_start_lock:
        storage = _get_storage()
        row = await storage.get_run_detail(run_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"Run LLM '{run_id}' no encontrado")
        if row.get('run_type') != 'llm' or row.get('milestone_state'):
            raise HTTPException(status_code=409, detail='Solo se pueden resolver runs LLM clásicos')
        if row['status'] not in ('in_progress', 'running'):
            return {'run_id': run_id, 'status': row['status']}
        if _current_run_id == run_id:
            raise HTTPException(status_code=409, detail='Live worker local; no se puede resolver')
        nonce = row.get('worker_nonce')
        if nonce and await asyncio.to_thread(probe_worker, storage._db._path, nonce) == 'alive':
            raise HTTPException(status_code=409, detail='Live worker lease held; no se puede resolver')
        if not await storage.resolve_worker_interrupted(run_id, nonce, row.get('worker_handshake')):
            raise HTTPException(status_code=409, detail='Worker ownership changed; vuelva a comprobar el run')
        return {'run_id': run_id, 'status': 'interrupted'}


@router.delete("/llm/runs/{run_id}")
async def delete_llm_run(run_id: str) -> dict:
    """Elimina un run LLM y todas sus iteraciones/estrategias."""
    if _current_run_id == run_id:
        raise HTTPException(
            status_code=409,
            detail=f"No se puede eliminar el run '{run_id}' mientras está en curso.",
        )
    storage = _get_storage()
    # Both DELETE routes remove from the same table: guard batch workers here too.
    if any(row['run_id'] == run_id for row in await reconcile_batch_workers()):
        raise HTTPException(status_code=409, detail=f"No se puede eliminar el run '{run_id}': worker activo o desconocido.")
    from backend.generator.run_recovery import reconcile_classic
    if any(item[0] == run_id for item in await reconcile_classic(storage)):
        raise HTTPException(status_code=409, detail=f"No se puede eliminar el run '{run_id}': worker activo o desconocido.")
    deleted = await storage.delete_run(run_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Run LLM '{run_id}' no encontrado")
    return {"run_id": run_id, "status": "deleted"}


# ── Ejemplos de uso (curl) ────────────────────────────────────────────────────
#
# POST /api/generator/run (auto mode, LONG, orderflow):
# curl -X POST http://localhost:8000/api/generator/run \
#   -H "Content-Type: application/json" \
#   -d '{
#     "mode": "auto",
#     "combinator": {
#       "modules": ["orderflow"],
#       "direction": "LONG",
#       "backtest_mode": "precise",
#       "max_strategies": 10
#     },
#     "date_from": "2026-01-01",
#     "date_to": "2026-03-01",
#     "min_profit_factor": 1.2,
#     "min_trades": 20
#   }'
#
# POST /api/generator/run-manual:
# curl -X POST http://localhost:8000/api/generator/run-manual \
#   -H "Content-Type: application/json" \
#   -d '{
#     "yaml_content": "name: test_manual\ndirection: LONG\n...",
#     "date_from": "2026-01-01",
#     "date_to": "2026-02-01"
#   }'
#
# GET /api/generator/status:
# curl http://localhost:8000/api/generator/status
#
# POST /api/generator/stop:
# curl -X POST http://localhost:8000/api/generator/stop \
#   -H "Content-Type: application/json" \
#   -d '{"run_id": "gen_1711234567"}'
#
# GET /api/generator/runs:
# curl "http://localhost:8000/api/generator/runs?limit=10"
#
# GET /api/generator/runs/{run_id}:
# curl http://localhost:8000/api/generator/runs/gen_1711234567
#
# GET /api/generator/runs/{run_id}/strategies (solo passed):
# curl "http://localhost:8000/api/generator/runs/gen_1711234567/strategies?passed_only=true"
#
# GET /api/generator/strategies/{id}:
# curl http://localhost:8000/api/generator/strategies/42
#
# GET /api/generator/strategies/{id}/yaml:
# curl http://localhost:8000/api/generator/strategies/42/yaml
#
# POST /api/generator/strategies/{id}/save (→ backend/signals/strategies/):
# curl -X POST http://localhost:8000/api/generator/strategies/42/save
#
# DELETE /api/generator/runs/{run_id}:
# curl -X DELETE http://localhost:8000/api/generator/runs/gen_1711234567
#
# GET /api/generator/catalog:
# curl http://localhost:8000/api/generator/catalog
#
# POST /api/generator/llm/runs (iniciar run LLM autónomo):
# curl -X POST http://localhost:8000/api/generator/llm/runs \
#   -H "Content-Type: application/json" \
#   -d '{
#     "run_config": {
#       "direction": "LONG",
#       "trigger_timeframes": ["5m", "15m"],
#       "backtest_mode": "fast",
#       "date_from": "2026-01-01",
#       "date_to": "2026-03-10",
#       "max_iterations": 10,
#       "indicator_filters": {"modules": ["orderflow", "general"]},
#       "source": "web"
#     },
#     "designer": {
#       "provider": "anthropic",
#       "target_passed": 3,
#       "max_budget_usd": 2.0,
#       "max_consecutive_failures": 5
#     }
#   }'
#
# POST /api/generator/llm/runs/{run_id}/stop:
# curl -X POST http://localhost:8000/api/generator/llm/runs/llm_1711234567/stop
#
# GET /api/generator/llm/runs/{run_id}/status:
# curl http://localhost:8000/api/generator/llm/runs/llm_1711234567/status
#
# GET /api/generator/llm/runs/{run_id}/iterations:
# curl "http://localhost:8000/api/generator/llm/runs/llm_1711234567/iterations?only_passed=false"
#
# GET /api/generator/llm/runs/{run_id}/top:
# curl "http://localhost:8000/api/generator/llm/runs/llm_1711234567/top?limit=5"
#
# GET /api/generator/llm/runs:
# curl "http://localhost:8000/api/generator/llm/runs?limit=10"
#
# DELETE /api/generator/llm/runs/{run_id}:
# curl -X DELETE http://localhost:8000/api/generator/llm/runs/llm_1711234567
#
# ── Fase 2: Trades por estrategia/run ─────────────────────────────────────────
#
# GET /api/generator/strategies/{id}/trades
# curl "http://localhost:8000/api/generator/strategies/1/trades?limit=50&sort=pnl_net&order=desc"
#
# GET /api/generator/strategies/{id}/trades/stats
# curl "http://localhost:8000/api/generator/strategies/1/trades/stats"
#
# GET /api/generator/runs/{run_id}/trades
# curl "http://localhost:8000/api/generator/runs/gen_001/trades?limit=100&pnl_filter=win"


# ── Modelos Pydantic — Trades (Fase 2) ────────────────────────────────────────

class TradeRow(BaseModel):
    """Fila individual de generator_trades serializada para la API."""
    id: int
    strategy_id: int
    run_id: str
    trade_idx: int
    trade_id: int | None = None
    strategy_name: str | None = None
    direction: str
    entry_time: int
    entry_price: float
    exit_time: int | None = None
    exit_price: float | None = None
    pnl_gross: float | None = None
    pnl_net: float | None = None
    pnl_pct: float | None = None
    entry_fee: float | None = None
    exit_fee: float | None = None
    fees: float | None = None
    exit_reason: str | None = None
    duration_seconds: float | None = None
    max_favorable: float | None = None
    max_adverse: float | None = None
    convergence_score: int | None = None
    market_mode: str | None = None
    position_size_usdt: float | None = None
    leverage: int | None = None
    is_partial: bool = False


class TradesListResponse(BaseModel):
    """Respuesta paginada de trades."""
    strategy_id: int | None = None
    run_id: str | None = None
    total: int
    offset: int
    limit: int
    trades: list[TradeRow]


class TradesStatsResponse(BaseModel):
    """Estadísticas agregadas de trades de una estrategia."""
    strategy_id: int
    total_trades: int
    wins: int
    losses: int
    breakevens: int
    win_rate: float
    total_pnl_net: float
    avg_pnl_net: float | None = None
    best_trade_pnl: float | None = None
    worst_trade_pnl: float | None = None
    avg_duration_seconds: float | None = None
    exit_reasons: dict[str, int]
    by_direction: dict[str, int]
    by_market_mode: dict[str, int]
    first_entry_time: int | None = None
    last_exit_time: int | None = None


# ── Whitelists de validación ───────────────────────────────────────────────────

_VALID_SORT_FIELDS = frozenset(
    {"trade_idx", "entry_time", "exit_time", "pnl_net", "pnl_pct", "duration_seconds"}
)
_VALID_ORDERS = frozenset({"asc", "desc"})
_VALID_PNL_FILTERS = frozenset({"win", "loss", "breakeven"})
_VALID_DIRECTIONS = frozenset({"LONG", "SHORT"})
_VALID_EXIT_REASONS = frozenset({
    "take_profit_1", "take_profit_2", "stop_loss", "trailing_stop",
    "max_hold_time", "context_invalidation", "exhaustion", "breakeven",
    "manual", "unknown",
})


def _validate_trades_params(
    sort: str,
    order: str,
    pnl_filter: str | None,
    direction: str | None,
) -> None:
    """Valida parámetros comunes de endpoints de trades. Lanza HTTPException 400 si falla."""
    if sort not in _VALID_SORT_FIELDS:
        raise HTTPException(
            status_code=400,
            detail=f"sort inválido: '{sort}'. Valores permitidos: {sorted(_VALID_SORT_FIELDS)}",
        )
    if order not in _VALID_ORDERS:
        raise HTTPException(
            status_code=400,
            detail=f"order inválido: '{order}'. Valores permitidos: asc, desc",
        )
    if pnl_filter is not None and pnl_filter not in _VALID_PNL_FILTERS:
        raise HTTPException(
            status_code=400,
            detail=f"pnl_filter inválido: '{pnl_filter}'. Valores permitidos: {sorted(_VALID_PNL_FILTERS)}",
        )
    if direction is not None and direction not in _VALID_DIRECTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"direction inválido: '{direction}'. Valores permitidos: LONG, SHORT",
        )


def _row_to_trade(d: dict) -> TradeRow:
    """Convierte un dict de sqlite a TradeRow normalizando is_partial."""
    d = dict(d)
    d["is_partial"] = bool(d.get("is_partial", 0))
    return TradeRow(**{k: v for k, v in d.items() if k in TradeRow.model_fields})


# ── Endpoints de trades (Fase 2) ───────────────────────────────────────────────

@router.get("/strategies/{strategy_id}/trades", response_model=TradesListResponse)
async def list_strategy_trades(
    strategy_id: int,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    sort: str = Query(default="trade_idx"),
    order: str = Query(default="asc"),
    pnl_filter: str | None = Query(default=None),
    exit_reason: str | None = Query(default=None),
    direction: str | None = Query(default=None),
    market_mode: str | None = Query(default=None),
    is_partial: bool | None = Query(default=None),
) -> TradesListResponse:
    """Lista trades de una estrategia con paginación, ordenación y filtros."""
    _validate_trades_params(sort, order, pnl_filter, direction)
    if exit_reason is not None and exit_reason not in _VALID_EXIT_REASONS:
        raise HTTPException(
            status_code=400,
            detail=f"exit_reason inválido: '{exit_reason}'. Valores conocidos: {sorted(_VALID_EXIT_REASONS)}",
        )

    storage = _get_storage()
    filters = {
        "pnl_filter": pnl_filter,
        "exit_reason": exit_reason,
        "direction": direction,
        "market_mode": market_mode,
        "is_partial": is_partial,
    }
    try:
        rows, total = await storage.list_strategy_trades(
            strategy_id=strategy_id,
            offset=offset,
            limit=limit,
            sort=sort,
            order=order,
            filters=filters,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Estrategia {strategy_id} no encontrada")
    except Exception as exc:
        logger.error("list_strategy_trades error: %s", exc)
        raise HTTPException(status_code=500, detail="Error interno consultando trades")

    return TradesListResponse(
        strategy_id=strategy_id,
        total=total,
        offset=offset,
        limit=limit,
        trades=[_row_to_trade(r) for r in rows],
    )


@router.get("/strategies/{strategy_id}/trades/stats", response_model=TradesStatsResponse)
async def get_strategy_trades_stats(strategy_id: int) -> TradesStatsResponse:
    """Estadísticas agregadas de trades de una estrategia (sin cargar todos los trades)."""
    storage = _get_storage()
    try:
        stats = await storage.get_strategy_trades_stats(strategy_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Estrategia {strategy_id} no encontrada")
    except Exception as exc:
        logger.error("get_strategy_trades_stats error: %s", exc)
        raise HTTPException(status_code=500, detail="Error interno consultando estadísticas")

    return TradesStatsResponse(**stats)


@router.get("/runs/{run_id}/trades", response_model=TradesListResponse)
async def list_run_trades(
    run_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    sort: str = Query(default="trade_idx"),
    order: str = Query(default="asc"),
    pnl_filter: str | None = Query(default=None),
    exit_reason: str | None = Query(default=None),
    direction: str | None = Query(default=None),
    market_mode: str | None = Query(default=None),
    is_partial: bool | None = Query(default=None),
    strategy_id: int | None = Query(default=None),
) -> TradesListResponse:
    """Lista trades de un run completo (cross-strategy) con paginación y filtros."""
    _validate_trades_params(sort, order, pnl_filter, direction)
    if exit_reason is not None and exit_reason not in _VALID_EXIT_REASONS:
        raise HTTPException(
            status_code=400,
            detail=f"exit_reason inválido: '{exit_reason}'. Valores conocidos: {sorted(_VALID_EXIT_REASONS)}",
        )

    storage = _get_storage()
    filters = {
        "pnl_filter": pnl_filter,
        "exit_reason": exit_reason,
        "direction": direction,
        "market_mode": market_mode,
        "is_partial": is_partial,
        "strategy_id": strategy_id,
    }
    try:
        rows, total = await storage.list_run_trades(
            run_id=run_id,
            offset=offset,
            limit=limit,
            sort=sort,
            order=order,
            filters=filters,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' no encontrado")
    except Exception as exc:
        logger.error("list_run_trades error: %s", exc)
        raise HTTPException(status_code=500, detail="Error interno consultando trades")

    return TradesListResponse(
        run_id=run_id,
        total=total,
        offset=offset,
        limit=limit,
        trades=[_row_to_trade(r) for r in rows],
    )
