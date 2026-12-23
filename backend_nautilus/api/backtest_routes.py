"""API endpoints for Nautilus backtester.

Routes:
- POST /api/nautilus/backtest/validate-yaml
      body: {yaml_content: string}
      Returns {valid, errors, warnings, strategy_name}.

- POST /api/nautilus/backtest/run
      body: {strategy?, yaml_content?, date_from, date_to, capital, leverage, slippage_pct, fees_pct}
      Accepts either strategy name (dropdown mode) or yaml_content (paste mode).
      Launches backtest as subprocess, returns {run_id, status: "running"}.

- GET  /api/nautilus/backtest/runs/{run_id}/status
      {status: running|done|error, progress_pct, started_at, finished_at, error_msg}

- GET  /api/nautilus/backtest/runs/{run_id}/result
      trades, metrics, equity_curve, report_text. 404 if not ready.

- GET  /api/nautilus/backtest/runs
      List of recent runs with summary.

- DELETE /api/nautilus/backtest/runs/{run_id}
      Clean up a finished run.

Implementation notes:
- Subprocess wraps scripts/run_backtest_nautilus.py using the Nautilus venv Python.
- In-memory job store + result files in results/nautilus_<run_id>/.
- No auth (local tool).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Optional

import yaml as _yaml

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.recorder.depth_l2_providers import MAX_DEPTH_LEVELS, depth_profile_metadata

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/nautilus/backtest")

# ── Constants ──────────────────────────────────────────────────────────────────

_PROJECT_ROOT = Path(__file__).parent.parent.parent  # RTB-Flow-v1.0/

# Nautilus venv Python — must have nautilus_trader installed. The venv is
# self-contained INSIDE the project root (.venv-nautilus/), so the project is
# portable: moving/cloning the repo keeps the path valid. An optional env var
# RTB_NAUTILUS_PYTHON overrides it for non-standard setups.
# Fallback: current Python (will fail at import time with a clear message).
_NAUTILUS_PYTHON_WIN = str(_PROJECT_ROOT / ".venv-nautilus" / "Scripts" / "python.exe")
_NAUTILUS_PYTHON_UNIX = str(_PROJECT_ROOT / ".venv-nautilus" / "bin" / "python")

_STRATEGIES_DIR = _PROJECT_ROOT / "backend" / "signals" / "strategies"


def resolve_runtime_paths(
    *, data_root: str | None = None, results_root: str | None = None, logs_root: str | None = None
) -> tuple[Path, Path, Path]:
    """Resolve mutable runtime paths, allowing the vertical harness to isolate them."""
    return (
        Path(data_root or os.environ.get("RTB_NAUTILUS_DATA_ROOT") or _PROJECT_ROOT / "data"),
        Path(results_root or os.environ.get("RTB_NAUTILUS_RESULTS_ROOT") or _PROJECT_ROOT / "results"),
        Path(logs_root or os.environ.get("RTB_NAUTILUS_LOGS_ROOT") or _PROJECT_ROOT / "logs"),
    )


_DATA_DIR, _RESULTS_DIR, _LOGS_DIR = resolve_runtime_paths()
_REPLAY_TRACKING_DIR = _RESULTS_DIR / "generator-replay-tracking"
_INITIAL_REPLAY_TRACKING_DIR = _REPLAY_TRACKING_DIR

def _tracking_root() -> Path:
    if _REPLAY_TRACKING_DIR == _INITIAL_REPLAY_TRACKING_DIR:
        return _RESULTS_DIR / 'generator-replay-tracking'
    return _REPLAY_TRACKING_DIR

_CLI_SCRIPT = _PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py"

_RUNS_MAX_KEEP = 30
_LOG_TAIL_BYTES = 64 * 1024
_PROGRESS_SCAN_BYTES = 256 * 1024

# Temp dir for inline YAML runs — created inside the run output dir.
_YAML_INLINE_FILENAME = "_strategy_inline.yaml"

_EXECUTION_MODES = {"compat_fixed_slippage", "nautilus_trade_fill", "nautilus_l2_fill"}
_PLANNER_MODES = {"strict", "warn", "compat"}


def _resolve_nautilus_python() -> str:
    """Return path to Nautilus venv Python, fallback to current interpreter.

    Resolution order: RTB_NAUTILUS_PYTHON env override → in-root .venv-nautilus
    (Windows then POSIX) → current interpreter.
    """
    override = os.environ.get("RTB_NAUTILUS_PYTHON")
    if override and os.path.exists(override):
        return override
    if os.path.exists(_NAUTILUS_PYTHON_WIN):
        return _NAUTILUS_PYTHON_WIN
    if os.path.exists(_NAUTILUS_PYTHON_UNIX):
        return _NAUTILUS_PYTHON_UNIX
    return sys.executable


# ── In-memory run store ────────────────────────────────────────────────────────

LimitFillRule = Literal["cross", "touch"]


class _BacktestRun:
    """Lifecycle: queued → running → done | error | cancelled."""

    def __init__(
        self,
        run_id: str,
        strategy: str,
        date_from: str,
        date_to: str,
        capital: float,
        leverage: int,
        slippage_pct: float,
        fees_pct: float,
        execution_mode: str = "nautilus_trade_fill",
        planner_mode: str = "warn",
        max_ticks: Optional[int] = None,
        use_indicator_cache: bool = False,
        yaml_inline: bool = False,
        cache_mode: str = "none",
        cache_dir: Optional[str] = None,
        depth_provider: dict[str, str] | None = None,
        depth_profile: dict | None = None,
        requested_limit_fill_rule: Optional[LimitFillRule] = None,
    ):
        self.run_id = run_id
        self.strategy = strategy
        self.date_from = date_from
        self.date_to = date_to
        self.capital = capital
        self.leverage = leverage
        self.slippage_pct = slippage_pct
        self.fees_pct = fees_pct
        self.execution_mode = execution_mode
        self.planner_mode = planner_mode
        self.max_ticks = max_ticks
        self.use_indicator_cache = use_indicator_cache
        self.yaml_inline = yaml_inline  # True when launched from paste mode
        self.cache_mode = cache_mode
        self.cache_dir = cache_dir
        self.depth_provider = depth_provider
        self.depth_profile = depth_profile
        self.requested_limit_fill_rule = requested_limit_fill_rule

        self.status = "queued"
        self.progress_pct: float = 0.0
        self.status_message: str = "Queued"
        self.started_at: float = 0.0
        self.finished_at: float = 0.0
        self.error_msg: Optional[str] = None
        self.out_dir: Optional[Path] = None
        self.log_path: Optional[Path] = None
        self.proc: Optional[subprocess.Popen] = None
        # FIX-10: result_class is only known after the run finishes (written to
        # metrics.json on disk). Cached lazily on first read so GET /runs can carry
        # the badge the RunHistory UI renders, without re-reading the file every list.
        self.result_class: Optional[str] = None

    def _load_result_class(self) -> Optional[str]:
        """Read result_class from metrics.json once, caching it. None if unavailable."""
        if self.result_class is not None:
            return self.result_class
        if self.status != "done" or self.out_dir is None:
            return None
        try:
            metrics_path = self.out_dir / "metrics.json"
            if metrics_path.exists():
                with open(metrics_path, "r", encoding="utf-8") as fh:
                    self.result_class = json.load(fh).get("result_class")
        except Exception:
            self.result_class = None
        return self.result_class

    def to_status_dict(self) -> dict:
        elapsed = None
        if self.started_at > 0:
            end = self.finished_at if self.finished_at > 0 else time.time()
            elapsed = round(end - self.started_at, 1)
        out = {
            "run_id": self.run_id,
            "strategy": self.strategy,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "capital": self.capital,
            "leverage": self.leverage,
            "slippage_pct": self.slippage_pct,
            "fees_pct": self.fees_pct,
            "execution_mode": self.execution_mode,
            "planner_mode": self.planner_mode,
            "max_ticks": self.max_ticks,
            "use_indicator_cache": self.use_indicator_cache,
            "cache_mode": self.cache_mode,
            "cache_dir": self.cache_dir,
            "status": self.status,
            "progress_pct": self.progress_pct,
            "status_message": self.status_message,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_seconds": elapsed,
            "error_msg": self.error_msg,
            "out_dir": str(self.out_dir) if self.out_dir else None,
            "yaml_inline": self.yaml_inline,
            # FIX-10: surface result_class for the RunHistory badge (done runs only).
            "result_class": self._load_result_class(),
            **self.limit_fill_request_metadata(),
        }
        if self.depth_provider is not None:
            out["depth_provider"] = self.depth_provider
        if self.depth_profile:
            out.update(self.depth_profile)
        return out

    def limit_fill_request_metadata(self) -> dict:
        if self.requested_limit_fill_rule is None:
            return {}
        return {"requested_limit_fill_rule": self.requested_limit_fill_rule}


_RUNS: dict[str, _BacktestRun] = {}
_GENERATOR_REPLAY_LOCK = threading.Lock()


def _tracking_identity(context: dict) -> dict:
    return {key: value for key, value in context.items() if key != "input_availability"}


# Retention: terminal 'error'/'cancelled' tracking records older than this are
# pruned. Non-terminal, interrupted and 'done' records (which can still back
# promotion through the existing gates) are never pruned.
_TRACKING_RETENTION_S = 30 * 86400
_TRACKING_PRUNE_INTERVAL_S = 3600
_last_tracking_prune = 0.0


def _prune_tracking_records(now: Optional[float] = None) -> int:
    """Remove expired terminal error/cancelled records; throttled, best effort."""
    import shutil
    global _last_tracking_prune
    now = time.time() if now is None else now
    root = _tracking_root()
    if now - _last_tracking_prune < _TRACKING_PRUNE_INTERVAL_S or not root.exists():
        return 0
    _last_tracking_prune = now
    removed = 0
    for path in root.iterdir():
        receipt = path / "terminal.json"
        try:
            if path.name.startswith(".") or path.is_symlink() or not path.is_dir() or not receipt.is_file():
                continue
            if now - receipt.stat().st_mtime < _TRACKING_RETENTION_S:
                continue
            # Only a receipt that validates against its launch record may drive deletion.
            from backend_nautilus.api import replay_tracking
            record = replay_tracking.load(root, path.name)
            if record is None or record.get("status") not in ("error", "cancelled"):
                continue
            shutil.rmtree(path)
            removed += 1
        except Exception as exc:  # best effort: never delete on doubt
            logger.warning("Skipping Replay tracking prune for %s: %s", path.name, exc)
    return removed


def _archive_stale_fresh_tracking(run_id: str) -> None:
    """A retried deterministic Fresh dispatch replaces its own stale tracking.

    Only reached after Fresh recovery found no live/recoverable artifacts and no
    active run joined. A failed/cancelled/interrupted record is archived (kept,
    hidden from scans) so the retry can track the new attempt; a completed or
    unreadable record still fails closed.
    """
    from backend_nautilus.api import replay_tracking
    root = _tracking_root()
    directory = root / run_id
    if not directory.exists():
        return
    try:
        record = replay_tracking.load(root, run_id)
    except (ValueError, OSError) as exc:
        raise replay_tracking.TrackingError(f"record {run_id}: {exc}") from exc
    status = (record or {}).get("status")
    if status not in ("error", "cancelled", "interrupted"):
        raise replay_tracking.TrackingError(f"record {run_id}: existing {status or 'unknown'} tracking")
    directory.rename(root / f".superseded-{run_id}-{time.time_ns()}")


def _find_associated_replay(context: dict) -> Optional[dict]:
    from backend_nautilus.api import replay_tracking
    identity = _tracking_identity(context)
    for run in list(_RUNS.values()):
        if run.status not in ("done", "error", "cancelled") and getattr(run, "tracking_identity", None) == identity:
            return run.to_status_dict()
    root = _tracking_root()
    if not root.exists():
        return None
    _prune_tracking_records()
    interrupted = []
    for path in root.iterdir():
        if not path.is_dir():
            continue
        try:
            record_context = replay_tracking.launch_context(root, path.name)
        except (ValueError, OSError) as exc:
            logger.warning("Skipping unreadable Replay tracking record %s: %s", path.name, exc)
            continue
        if _tracking_identity(record_context) != identity:
            logger.warning("Skipping unrelated Replay tracking record %s", path.name)
            continue
        try:
            record = replay_tracking.load(root, path.name)
        except (ValueError, OSError) as exc:
            raise replay_tracking.TrackingError(f"record {path.name}: {exc}") from exc
        if record and record["status"] == "interrupted":
            # Old records predate started_at; normal run IDs contain epoch seconds.
            match = re.match(r"naut_(\d+)_", path.name)
            started_at = record.get("started_at")
            if started_at is None:
                started_at = int(match.group(1)) if match else None
            if started_at is not None and (isinstance(started_at, bool)
                    or not isinstance(started_at, (int, float))
                    or not math.isfinite(started_at) or started_at < 0):
                raise replay_tracking.TrackingError(f"record {path.name}: invalid started_at")
            interrupted.append({"run_id": path.name, "status": "interrupted", "started_at": started_at})
    return max(interrupted, key=lambda item: (item["started_at"] or 0, item["run_id"])) if interrupted else None


def _finish_replay_tracking(run_id: str, status: str) -> None:
    from backend_nautilus.api import replay_tracking
    for attempt in range(2):
        try:
            replay_tracking.finish(_tracking_root(), run_id, status)
            return
        except (OSError, ValueError):
            logger.exception("Replay tracking finalization failed for %s (attempt %s)", run_id, attempt + 1)


def _prune_runs() -> None:
    if len(_RUNS) <= _RUNS_MAX_KEEP:
        return
    terminal = [r for r in list(_RUNS.values()) if r.status in ("done", "error", "cancelled")]
    terminal.sort(key=lambda r: r.started_at)
    excess = len(_RUNS) - _RUNS_MAX_KEEP
    for r in terminal[:excess]:
        _RUNS.pop(r.run_id, None)


# ── Validation helpers ────────────────────────────────────────────────────────

def _list_strategies() -> list[str]:
    """Return sorted list of strategy names (without extension)."""
    if not _STRATEGIES_DIR.is_dir():
        return []
    return sorted(
        f.name.replace(".yaml", "").replace(".yml", "")
        for f in _STRATEGIES_DIR.iterdir()
        if f.suffix in (".yaml", ".yml")
    )


def _strategy_exists(name: str) -> bool:
    for ext in (".yaml", ".yml"):
        if (_STRATEGIES_DIR / f"{name}{ext}").exists():
            return True
    return False


def _parse_date(s: str) -> Optional[datetime]:
    try:
        return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _check_data_available(date_from: str, date_to: str) -> list[str]:
    """Return list of days in range that have aggTrades parquet available."""
    agg_dir = _DATA_DIR / "btcusdt" / "aggTrades"
    if not agg_dir.is_dir():
        return []
    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    available = []
    while dt <= dt_end:
        day_str = dt.strftime("%Y-%m-%d")
        if (agg_dir / f"{day_str}.parquet").exists():
            available.append(day_str)
        dt += timedelta(days=1)
    return available


# ── Result loading helpers ─────────────────────────────────────────────────────

def _json_safe(obj: object) -> object:
    """Recursively replace non-finite floats (Infinity/-Infinity/NaN) with None.

    FIX-7: for a zero-loss run the backtester writes profit_factor / sortino_ratio
    as float('inf'); json.dump emits a bare ``Infinity`` token, which the browser's
    JSON.parse rejects (and Starlette's allow_nan=False serializer would 500 on).
    Sanitizing at the HTTP boundary keeps the endpoint returning valid JSON for the
    BEST runs. Mirrors generator_routes._coerce_deep, but maps every non-finite to
    null (a large sentinel would misread here as a real, sortable metric).
    """
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    return obj


def _load_result(run: _BacktestRun) -> dict:
    """Load trades.json, metrics.json, equity.json, report.txt from out_dir."""
    if run.out_dir is None or not run.out_dir.is_dir():
        raise FileNotFoundError("Output directory not found")

    result: dict = {}

    trades_path = run.out_dir / "trades.json"
    if trades_path.exists():
        with open(trades_path, "r", encoding="utf-8") as fh:
            result["trades"] = json.load(fh)
    else:
        result["trades"] = []

    metrics_path = run.out_dir / "metrics.json"
    if metrics_path.exists():
        with open(metrics_path, "r", encoding="utf-8") as fh:
            result["metrics"] = json.load(fh)
    else:
        result["metrics"] = {}

    equity_path = run.out_dir / "equity.json"
    if equity_path.exists():
        with open(equity_path, "r", encoding="utf-8") as fh:
            result["equity_curve"] = json.load(fh)
    else:
        result["equity_curve"] = []

    report_path = run.out_dir / "report.txt"
    if report_path.exists():
        with open(report_path, "r", encoding="utf-8") as fh:
            result["report_text"] = fh.read()
    else:
        result["report_text"] = ""

    # FIX-7: strip non-finite floats before the value leaves the HTTP boundary.
    return _json_safe(result)  # type: ignore[return-value]


# ── Progress parser ────────────────────────────────────────────────────────────

def _parse_progress_from_log(log_path: Path, total_days: int) -> tuple[float, str]:
    """Estimate progress_pct and status message from the backtest log.

    Model:
      - No day lines yet  → 5.0%, "Starting..."
      - "Day N/M" with no completed-day summary → small in-day pct, "Processing day N of M"
      - "Day N/M" + C completed summaries → C/M*100 + running bonus, "C of M days completed"
      - 100% is set ONLY by the watcher when subprocess exits with rc=0.
    """
    if not log_path or not log_path.exists() or total_days == 0:
        return 0.0, "Starting..."

    try:
        import re

        content = _read_log_tail(log_path, max_bytes=_PROGRESS_SCAN_BYTES)

        # Completed day summaries: "[Nautilus]   YYYY-MM-DD: N trades | ..."
        completed_dates: set[str] = set(
            re.findall(r"\[Nautilus\]   (\d{4}-\d{2}-\d{2}):", content)
        )
        completed = len(completed_dates)

        # Current processing day from last "Day N/M: YYYY-MM-DD" line
        day_matches = re.findall(
            r"\[Nautilus\] Day (\d+)/(\d+): (\d{4}-\d{2}-\d{2})", content
        )

        if not day_matches:
            # Subprocess started but hasn't printed any day line yet
            return 5.0, "Starting..."

        current_day = int(day_matches[-1][0])
        current_date = day_matches[-1][2]

        # Base progress from completed day summaries (ground truth)
        base_pct = (completed / total_days) * 100.0 if completed > 0 else 0.0

        if current_day > completed:
            # Intra-day interpolation: estimate how far into the current day we are
            # from the ts of the last native-entry log line (entries span the whole
            # UTC day). Without this the bar appears frozen at base_pct for the whole
            # duration of a tick-dense day. The fraction is capped at <1 day so it
            # can never overtake the next completed-day ground truth.
            one_day_slice = 100.0 / total_days
            intraday_frac = 0.15  # fallback when no ts available
            entry_ts = re.findall(r"native entry submitted.*?ts=(\d{13})", content)
            if entry_ts:
                last_ts_ms = int(entry_ts[-1])
                # ms since UTC midnight of the day / ms-in-a-day → [0, 1)
                day_start_ms = (last_ts_ms // 86_400_000) * 86_400_000
                intraday_frac = max(0.0, min(0.95, (last_ts_ms - day_start_ms) / 86_400_000))
            running_bonus = one_day_slice * intraday_frac
            progress = min(99.0, base_pct + running_bonus)
            status = f"Processing day {current_day} of {total_days} ({current_date})"
        else:
            progress = min(99.0, base_pct)
            status = f"Completed {completed} of {total_days} days"

        return round(progress, 1), status

    except Exception:
        return 0.0, "Starting..."


def _read_log_tail(log_path: Path, max_bytes: int = _LOG_TAIL_BYTES) -> str:
    """Read at most max_bytes from the end of a UTF-8 log file."""
    if not log_path or not log_path.exists():
        return ""
    size = log_path.stat().st_size
    with open(log_path, "rb") as fh:
        if size > max_bytes:
            fh.seek(-max_bytes, os.SEEK_END)
        data = fh.read()
    return data.decode("utf-8", errors="replace")


async def _wait_for_process_exit(proc: Any) -> int:
    """Keep the process watcher alive when ``asyncio.run`` cancels children.

    CLI composition owns a short-lived event loop.  Its shutdown cancels the
    watcher immediately after launch; shielding the blocking wait preserves
    the real subprocess lifecycle so Fresh artifacts are finalized only after
    the process has actually exited.
    """
    wait_task = asyncio.create_task(asyncio.to_thread(proc.wait))
    try:
        return int(await asyncio.shield(wait_task))
    except asyncio.CancelledError:
        return int(await wait_task)


def _start_process_watcher(
    proc: Any, on_exit: Callable[[int], None], *, name: str = "process-watcher"
) -> threading.Thread:
    """Watch and finalize a subprocess independently of an asyncio loop.

    API servers own long-lived event loops, but CLI composition invokes this
    route inside ``asyncio.run``.  A loop-owned task is cancelled as soon as
    the route returns, and Python's bounded executor shutdown can abandon its
    callback before a long backtest exits.  A non-daemon thread owns both the
    blocking wait and completion callback, so the process cannot outlive its
    durable finalization.
    """

    def _target() -> None:
        try:
            returncode = int(proc.wait())
        except Exception:
            logger.exception("Subprocess watcher failed while waiting")
            returncode = -1
        on_exit(returncode)

    watcher = threading.Thread(target=_target, name=name, daemon=False)
    watcher.start()
    return watcher


# ── YAML validation helper ─────────────────────────────────────────────────────

def _validate_yaml_content_static(yaml_content: str) -> dict:
    """Parse and structurally validate a YAML strategy string.

    Runs TWO layers so the API pre-flight agrees with runtime ``load_strategies``:
      1. backend.signals.strategy_validator.validate_strategy_dict — the LEGACY
         structural checks (name-safe regex, exit_config-or-exit_conditions
         required, timeframe whitelist, …). Registry-free.
      2. The CANONICAL Nautilus load-time validator
         (backend_nautilus.signals.strategy_loader.parse_strategy_dict +
         validate_and_normalize_strategy) — the SAME code the loader runs. This
         is the fix for the drift where a YAML could pass /validate-yaml (legacy
         only) and then raise StrategyValidationError at load (or vice-versa):
         anything the loader rejects, the API now rejects too.

    Returns:
        {valid: bool, errors: list[str], warnings: list[str], strategy_name: str | None}
    """
    errors: list[str] = []
    warnings: list[str] = []
    strategy_name: Optional[str] = None

    # 1. Parse YAML
    try:
        yaml_dict = _yaml.safe_load(yaml_content)
    except Exception as exc:
        return {
            "valid": False,
            "errors": [f"YAML parse error: {exc}"],
            "warnings": [],
            "strategy_name": None,
        }

    if not isinstance(yaml_dict, dict):
        return {
            "valid": False,
            "errors": ["YAML root must be a mapping (dict), not a list or scalar"],
            "warnings": [],
            "strategy_name": None,
        }

    strategy_name = yaml_dict.get("name") if isinstance(yaml_dict.get("name"), str) else None

    # 2. Legacy structural validation (no registry needed). Kept separate so its
    #    checks that are STRICTER than the canonical engine can be reconciled below.
    legacy_errors: list[str] = []
    try:
        from backend.signals.strategy_validator import validate_strategy_dict
        legacy_errors = list(validate_strategy_dict(yaml_dict))
    except ImportError as exc:
        warnings.append(f"Could not import structural validator: {exc}")

    # 3. Canonical Nautilus load-time validation — the SAME path the runtime
    #    loader uses. Guarantees the API rejects anything the loader would reject.
    canonical_errors: list[str] = []
    # A-LOW1: whether the canonical validator actually ran. If its import fails we
    # CANNOT green-light the strategy (the canonical layer is the source of truth
    # for what the loader accepts) — fail CLOSED and skip the legacy-error
    # reconciliation below (which trusts a clean canonical pass).
    canonical_ran = False
    try:
        from backend_nautilus.signals.strategy_loader import (
            parse_strategy_dict,
            reject_duplicate_evaluation_keys,
        )
        from backend_nautilus.signals.strategy_validator import (
            StrategyValidationError,
            validate_and_normalize_strategy,
        )
        canonical_ran = True
        try:
            reject_duplicate_evaluation_keys(
                yaml_content, yaml_dict, source=strategy_name or "<inline>"
            )
            parsed = parse_strategy_dict(yaml_dict, source=strategy_name or "<inline>")
            if parsed is not None:
                validate_and_normalize_strategy(
                    parsed, yaml_dict, source=strategy_name or "<inline>"
                )
        except StrategyValidationError as exc:
            canonical_errors.append(str(exc))
        except Exception as exc:  # noqa: BLE001
            # Never let a malformed-shape YAML 500 the validate endpoint — any
            # unexpected error from the canonical parse becomes a validation error
            # so the caller gets {valid: False} instead of a server crash.
            canonical_errors.append(
                f"validación canónica falló: {type(exc).__name__}: {exc}"
            )
    except ImportError as exc:
        # A-LOW1: FAIL-CLOSED. The endpoint must not report valid=True for a
        # strategy it could not actually validate against the loader. (Both modules
        # are always importable in practice, so this only changes the degraded
        # import path.)
        canonical_errors.append(
            f"validador canónico no disponible (ImportError: {exc}); no se puede "
            f"validar contra el loader — se rechaza fail-closed"
        )

    # Reconcile inverse drift: the canonical Nautilus loader DEFAULTS
    # position_size.sizing_mode to "convergence" (strategy_loader.py), whereas the
    # retired legacy validator REQUIRES it explicitly. When the canonical engine —
    # the one that actually runs the strategy — accepts the YAML, a legacy-only
    # sizing_mode complaint must NOT mark a loadable strategy invalid; surface it as
    # a warning instead. Legacy checks the canonical layer does NOT cover (e.g. name)
    # stay as hard errors.
    if canonical_ran and not canonical_errors:
        # Only reconcile when the canonical layer ACTUALLY ran AND accepted the
        # strategy (A-LOW1: a fail-closed unavailable canonical validator must NOT
        # let legacy errors be demoted). Each reconciled legacy message is one the
        # canonical loader is KNOWN to accept — demoting it to a warning is safe
        # precisely because a clean canonical pass proves the loader would load it.
        #
        # EXACT/prefix match (NOT substring): legacy errors interpolate user strings
        # (name/module/timeframe), and a naive `"sizing_mode" in e` would demote a
        # real name/module error whose text happens to contain that token (e.g. a
        # name "../../sizing_mode" bypassing the name-safe guard). Mirror the
        # sizing_mode precedent for every reconciled message.
        #
        #   1. "position_size.sizing_mode: requerido" — the canonical loader DEFAULTS
        #      sizing_mode to "convergence" (strategy_loader). Prefix-match the FULL
        #      message so a future value-level check like "position_size.sizing_mode
        #      inválido: '<user value>'" is NEVER demoted (only the absence-of-key).
        #   2. "required_conditions: debe ser una lista no vacía" — A2: the canonical
        #      loader treats empty required_conditions as vacuously True (a legit
        #      N-of-M-only strategy). A strategy with NEITHER required NOR optional
        #      is rejected by the canonical layer ("sin condiciones"), so this only
        #      demotes when canonical genuinely accepted → optional covers the gate.
        #   3. "falta exit_config ... o exit_conditions ..." — the canonical loader
        #      does NOT require exit_config/exit_conditions; it requires stop_loss
        #      (top-level OR exit_config.stop_loss). When canonical accepts, a valid
        #      stop is present, so the legacy exit-block requirement is redundant.
        #      A genuinely stop-less strategy makes canonical emit "falta stop_loss"
        #      → canonical_errors non-empty → this branch is skipped (no demotion).
        _SIZING_MODE_REQUIRED = "position_size.sizing_mode: requerido"
        _REQUIRED_NONEMPTY = "required_conditions: debe ser una lista no vacía"
        # FIX 6b: pin the FULL legacy message (not the partial "falta exit_config")
        # so a future value-level legacy error that merely STARTS with "falta
        # exit_config" cannot be wrongly demoted — mirrors the sizing_mode precedent.
        _EXIT_BLOCK_REQUIRED = (
            "falta exit_config (dict no vacío) o exit_conditions (list no vacía)"
        )

        def _demote_note(msg: str) -> str:
            # FIX 6b: an EXPLICIT branch per demotable prefix — no "else = exit
            # block" fallthrough. _is_demotable is the sole gate for what reaches
            # here, so any message that is not one of the three known prefixes is
            # an unreachable programming error, not a silent exit-block note.
            if msg.startswith(_SIZING_MODE_REQUIRED):
                return " (aviso: el motor canónico usa 'convergence' por defecto)"
            if msg.startswith(_REQUIRED_NONEMPTY):
                return (
                    " (aviso: el motor canónico acepta required_conditions vacío "
                    "cuando optional_conditions cubre el gate)"
                )
            if msg.startswith(_EXIT_BLOCK_REQUIRED):
                return (
                    " (aviso: el motor canónico requiere stop_loss, no exit_config/"
                    "exit_conditions — el stop presente ya satisface el loader)"
                )
            raise AssertionError(
                f"_demote_note called on a non-demotable message: {msg!r} "
                "(_is_demotable and _demote_note are out of sync)"
            )

        def _is_demotable(msg: str) -> bool:
            return (
                msg.startswith(_SIZING_MODE_REQUIRED)
                or msg.startswith(_REQUIRED_NONEMPTY)
                or msg.startswith(_EXIT_BLOCK_REQUIRED)
            )

        kept, demoted = [], []
        for e in legacy_errors:
            (demoted if _is_demotable(e) else kept).append(e)
        legacy_errors = kept
        for e in demoted:
            warnings.append(f"{e}{_demote_note(e)}")

    errors.extend(legacy_errors)
    errors.extend(canonical_errors)

    # NOTE (JD follow-up): an explicitly-empty allowed_market_modes is now a HARD
    # REJECT in the canonical validator (validate_and_normalize_strategy) — [] means
    # the entry gate never matches, so the strategy would never enter (dead config).
    # The canonical layer therefore returns valid=False for it; no warning needed here
    # (the earlier "empty = sin restricción" warning was WRONG — empty ≠ unrestricted).
    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "strategy_name": strategy_name,
    }


def _should_warn_zero_slippage_native(execution_mode: str, slippage_pct: float) -> bool:
    """L1 (fill-fidelity R2): pure predicate — True when a native
    (nautilus_trade_fill) request has its post-hoc execution haircut disabled
    via slippage_pct <= 0. Mirrors
    `scripts/run_backtest_nautilus.py::_should_warn_zero_slippage_native`
    (duplicated, not imported, since `scripts/` is not import-safe as a
    package from the API process).

    R3-004: unified to `<= 0` for consistency with the CLI/WFO predicates.
    `body.slippage_pct < 0` is already REJECTED with a 400 at the request
    validation gate above (see the `math.isfinite(...) or ... < 0` check), so
    in practice this only ever sees 0 or positive values here."""
    return execution_mode == "nautilus_trade_fill" and slippage_pct <= 0


# ── Cache request resolution ───────────────────────────────────────────────────

_CACHE_MODES = {"none", "nautilus_native"}

_LEGACY_CACHE_REMOVED_MESSAGE = (
    "use_indicator_cache and the legacy indicator cache have been removed; "
    "use cache_mode='nautilus_native' or 'none'"
)


def _resolve_cache_request(body: RunBody) -> tuple[str, Optional[str], list[str]]:
    """Normalise and validate cache_mode / use_indicator_cache / cache_dir.

    The legacy indicator-cache bridge has been removed entirely. Any attempt
    to select it (via `cache_mode='legacy'` or the deprecated
    `use_indicator_cache=True` flag) is REJECTED with HTTP 400 instead of
    being silently coerced to a supported mode.

    Returns:
        (resolved_cache_mode, resolved_cache_dir, warnings)

    Raises:
        HTTPException(400) on illegal combinations or removed legacy selection.
    """
    resolved_mode = body.cache_mode or "none"
    warnings: list[str] = []

    if body.use_indicator_cache is True or resolved_mode == "legacy":
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Legacy indicator cache removed",
                "errors": [_LEGACY_CACHE_REMOVED_MESSAGE],
            },
        )

    # Nautilus-native requires compat_fixed_slippage
    if resolved_mode == "nautilus_native" and body.execution_mode != "compat_fixed_slippage":
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Incompatible cache and execution mode",
                "errors": [
                    "cache_mode='nautilus_native' requires "
                    "execution_mode='compat_fixed_slippage'"
                ],
            },
        )

    # Resolve cache directory
    if resolved_mode == "nautilus_native" and body.cache_dir:
        resolved_cache_dir = body.cache_dir.strip() or None
    else:
        resolved_cache_dir = None  # silently ignore stale values

    return resolved_mode, resolved_cache_dir, warnings


# ── Endpoints ─────────────────────────────────────────────────────────────────

class ValidateYamlBody(BaseModel):
    yaml_content: str


@router.post("/validate-yaml")
async def validate_yaml(body: ValidateYamlBody) -> dict:
    """Validate a YAML strategy string without saving it to disk.

    Runs structural validation (field presence, operators, direction, sizing).
    Does NOT validate indicator existence against the registry (that happens at
    backtest runtime). Returns immediately — no subprocess launched.

    Response: {valid, errors, warnings, strategy_name}
    """
    if not body.yaml_content or not body.yaml_content.strip():
        raise HTTPException(status_code=400, detail="yaml_content must not be empty")
    return _validate_yaml_content_static(body.yaml_content)


class RunBody(BaseModel):
    # Retain unknown fields only long enough to reject them for the strictly
    # authority-bound L2 lane. Existing non-L2 requests keep their historical
    # tolerant request behavior.
    model_config = ConfigDict(extra="allow")

    strategy: Optional[str] = None
    yaml_content: Optional[str] = None
    date_from: str
    date_to: str
    signal_start: Optional[str] = None
    capital: float = 500.0
    leverage: int = 5
    slippage_pct: float = 0.01
    fees_pct: float = 0.055
    execution_mode: str = "nautilus_trade_fill"
    planner_mode: str = "warn"
    depth_provider: Literal["live", "cryptohftdata"] | None = None
    depth_profile: Literal["full", "live-like"] | None = None
    depth_levels: int | None = Field(default=None, strict=True, ge=1, le=MAX_DEPTH_LEVELS)
    max_ticks: Optional[int] = None
    cache_mode: Literal["none", "nautilus_native", "legacy"] = "none"
    cache_dir: Optional[str] = None
    use_indicator_cache: bool = False  # REMOVED: rejected with 400; use cache_mode
    # ADR-0008 escape hatch: native_bracket_exits is now the CLI default (tick-level
    # intrabar SL/TP fills). During the deprecation window the API still exposes an
    # explicit opt-out to the legacy bar_close_heuristic exit model. Default False
    # keeps the tick default unchanged; only appends --legacy-bar-exits when True.
    legacy_bar_exits: bool = False
    # Fidelity & stress knobs. Previously CLI-only, which meant every run
    # launched from the UI was silently pinned to the zero-latency,
    # taker-only, no-parity-check baseline.
    maker_fees_pct: float = 0.02
    limit_fill_rule: Optional[LimitFillRule] = Field(
        default=None,
        description="Maker Replay fill rule. Omit for the CLI default (cross); ignored for non-maker strategies.",
    )
    latency_ms: float = 0.0
    insert_latency_ms: float = 0.0
    cancel_latency_ms: float = 0.0
    imbalance_warmup_days: int = 0
    parity_report: bool = False
    expected_binding: Optional[dict[str, Any]] = None
    l2_manifest_path: Optional[str] = None
    l2_authority_path: Optional[str] = None
    l2_project_id: Optional[str] = None
    generator_association: Optional[dict[str, Any]] = None
    supersede_interrupted: bool = False


_L2_SHELL_METACHARACTERS = frozenset(";&|`$<>\r\n")


def _validate_l2_api_request(body: RunBody) -> tuple[str, str, str]:
    """Validate the API's narrow L2 admission before any legacy discovery."""
    extra = body.model_extra or {}
    if extra or "limit_fill_rule" in body.model_fields_set:
        raise HTTPException(
            status_code=400,
            detail="nautilus_l2_fill rejects removed or unknown controls",
        )
    if body.yaml_content and body.yaml_content.strip():
        raise HTTPException(
            status_code=400,
            detail="nautilus_l2_fill rejects inline YAML; the bundle binds its strategy",
        )
    if body.cache_mode != "none" or body.cache_dir or body.use_indicator_cache:
        raise HTTPException(
            status_code=400,
            detail="nautilus_l2_fill does not support cache controls",
        )
    if body.legacy_bar_exits or body.parity_report or body.max_ticks is not None:
        raise HTTPException(
            status_code=400,
            detail="nautilus_l2_fill rejects legacy execution controls",
        )

    values = (
        ("l2_manifest_path", body.l2_manifest_path, True),
        ("l2_authority_path", body.l2_authority_path, True),
        ("l2_project_id", body.l2_project_id, False),
    )
    admitted: list[str] = []
    for name, value, is_path in values:
        normalized = value.strip() if isinstance(value, str) else ""
        if not normalized:
            raise HTTPException(status_code=400, detail=f"{name} is required for nautilus_l2_fill")
        if any(character in normalized for character in _L2_SHELL_METACHARACTERS):
            raise HTTPException(status_code=400, detail=f"unsafe {name} for nautilus_l2_fill")
        if is_path and (Path(normalized).suffix != ".json" or not Path(normalized).is_file()):
            raise HTTPException(status_code=400, detail=f"invalid {name} for nautilus_l2_fill")
        if not is_path and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", normalized) is None:
            raise HTTPException(status_code=400, detail=f"invalid {name} for nautilus_l2_fill")
        admitted.append(normalized)
    return tuple(admitted)  # type: ignore[return-value]


@router.post("/run")
async def run_backtest(body: RunBody, response: Response) -> dict:
    """Launch a Nautilus backtest as a subprocess.

    Accepts either:
    - body.strategy (str) — name of a saved strategy YAML in backend/signals/strategies/
    - body.yaml_content (str) — raw YAML pasted directly (inline mode)

    Validates strategy/YAML and dates before launching. Returns immediately with
    run_id and status=running. Poll /runs/{run_id}/status for progress.
    """
    is_l2 = body.execution_mode == "nautilus_l2_fill"
    if body.depth_levels is not None and body.depth_profile != "live-like":
        raise HTTPException(status_code=400, detail="depth_levels requires depth_profile live-like")
    if body.depth_profile == "live-like" and body.depth_provider is None:
        raise HTTPException(status_code=400, detail="depth_profile live-like requires depth_provider")
    nonstandalone = (
        body.cache_mode != "none" or body.use_indicator_cache or body.parity_report
        or body.generator_association is not None or body.expected_binding is not None
    )
    if body.depth_provider is not None and (is_l2 or nonstandalone):
        raise HTTPException(
            status_code=400,
            detail="depth_provider requires a standalone raw-L2 Replay without cache or parity report",
        )
    if body.depth_profile is not None:
        if is_l2:
            raise HTTPException(status_code=400, detail="depth_profile is not supported with nautilus_l2_fill")
        if nonstandalone:
            raise HTTPException(status_code=400, detail="depth_profile requires a standalone Replay without cache or parity report")
    tracking_context = None
    generator_fill_rule = None
    # Bound replays do not seal this Lab-only execution override.
    if body.limit_fill_rule is not None and (body.expected_binding is not None or body.generator_association is not None):
        raise HTTPException(status_code=409, detail="limit_fill_rule is not supported on bound Replay requests")
    if body.signal_start is not None and (is_l2 or body.cache_mode != "none" or body.generator_association is not None):
        raise HTTPException(status_code=422, detail="signal_start solo está disponible para Fresh Replay sin asociación de Generator")
    if body.generator_association is not None:
        association = body.generator_association
        if set(association) != {"strategy_id", "generator_run_id"} or type(association.get("strategy_id")) is not int or not isinstance(association.get("generator_run_id"), str):
            raise HTTPException(status_code=400, detail="invalid generator association")
        storage = _get_generator_storage()
        row = await storage.get_strategy_by_id(association["strategy_id"])
        if not row or row.get("run_id") != association["generator_run_id"]:
            raise HTTPException(status_code=409, detail="generator association mismatch")
        config = await storage.get_run_config_dict(association["generator_run_id"])
        from backend.api.generator_routes import _full_replay_window
        full_from, full_to = _full_replay_window(config)
        from backend.generator.replay_approval import ReplayApprovalError, run_economics
        try:
            economics, _ = run_economics(config)
        except (ReplayApprovalError, TypeError, OverflowError) as exc:
            raise HTTPException(status_code=409, detail=f"invalid generator economics: {exc}") from exc
        if any(getattr(body, key) != value for key, value in economics.items()):
            raise HTTPException(status_code=409, detail="generator replay economics mismatch")
        fingerprint = yaml_identity_fingerprint(body.yaml_content or "")
        if (not fingerprint or fingerprint != yaml_identity_fingerprint(row.get("yaml_content") or "")
                or body.date_from != full_from or body.date_to != full_to
                or body.capital != (config.get("initial_capital") if config.get("initial_capital") is not None else 500)
                or body.leverage != (config.get("leverage") if config.get("leverage") is not None else 5)
                or body.execution_mode != "nautilus_trade_fill" or body.cache_mode != "none"
                or body.max_ticks is not None or body.legacy_bar_exits or body.use_indicator_cache):
            raise HTTPException(status_code=409, detail="generator replay context mismatch")
        tracking_context = {**association, "yaml_fingerprint": fingerprint,
            "date_from": body.date_from, "date_to": body.date_to, "capital": body.capital,
            "leverage": body.leverage, "slippage_pct": body.slippage_pct, "fees_pct": body.fees_pct,
            "maker_fees_pct": body.maker_fees_pct, "planner_mode": body.planner_mode,
            "latency_ms": body.latency_ms, "insert_latency_ms": body.insert_latency_ms,
            "cancel_latency_ms": body.cancel_latency_ms, "imbalance_warmup_days": body.imbalance_warmup_days,
            "parity_report": body.parity_report,
            "execution_mode": body.execution_mode, "cache_mode": body.cache_mode}
    has_strategy = bool(body.strategy and body.strategy.strip())
    has_yaml = bool(body.yaml_content and body.yaml_content.strip())

    if body.expected_binding is not None:
        from backend_nautilus.api.fresh_run_artifacts import (
            validate_fresh_launch_binding,
        )

        try:
            validate_fresh_launch_binding(
                body.expected_binding,
                date_from=body.date_from, date_to=body.date_to,
                signal_start=body.signal_start,
                capital=body.capital, leverage=body.leverage,
                slippage_pct=body.slippage_pct, fees_pct=body.fees_pct,
                maker_fees_pct=body.maker_fees_pct, cache_mode=body.cache_mode,
                execution_mode=body.execution_mode, planner_mode=body.planner_mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Validate dates
    dt_from = _parse_date(body.date_from)
    dt_to = _parse_date(body.date_to)
    if dt_from is None or dt_to is None:
        raise HTTPException(status_code=400, detail="date_from/date_to must be YYYY-MM-DD")
    if dt_from > dt_to:
        raise HTTPException(status_code=400, detail="date_from must be <= date_to")
    if body.signal_start is not None:
        dt_signal = _parse_date(body.signal_start)
        if (re.fullmatch(r"\d{4}-\d{2}-\d{2}", body.signal_start) is None
                or dt_signal is None or not dt_from < dt_signal <= dt_to):
            raise HTTPException(status_code=422, detail="signal_start debe ser YYYY-MM-DD y cumplir date_from < signal_start <= date_to")

    # Validate numeric params.
    # NaN/±Infinity survive plain `< 0 or > MAX` comparisons (every comparison with
    # NaN is False) and json.loads accepts the bare `NaN`/`Infinity` tokens, so each
    # float bound below is guarded with math.isfinite() first (FIX-4). leverage /
    # imbalance_warmup_days are pydantic ints — a non-finite value fails coercion
    # (422) before reaching here, so they need no isfinite guard.
    if not math.isfinite(body.capital) or body.capital <= 0:
        raise HTTPException(status_code=400, detail="capital must be > 0")
    if body.leverage < 1 or body.leverage > 125:
        raise HTTPException(status_code=400, detail="leverage must be between 1 and 125")
    if not math.isfinite(body.slippage_pct) or body.slippage_pct < 0 or body.slippage_pct > 1:
        raise HTTPException(status_code=400, detail="slippage_pct must be between 0 and 1")
    if not math.isfinite(body.fees_pct) or body.fees_pct < 0 or body.fees_pct > 1:
        raise HTTPException(status_code=400, detail="fees_pct must be between 0 and 1")
    if body.execution_mode not in _EXECUTION_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"execution_mode must be one of {sorted(_EXECUTION_MODES)}",
        )
    if body.planner_mode not in _PLANNER_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"planner_mode must be one of {sorted(_PLANNER_MODES)}",
        )
    if body.max_ticks is not None and body.max_ticks < 1:
        raise HTTPException(status_code=400, detail="max_ticks must be >= 1 when provided")
    if not math.isfinite(body.maker_fees_pct) or body.maker_fees_pct < 0 or body.maker_fees_pct > 1:
        raise HTTPException(status_code=400, detail="maker_fees_pct must be between 0 and 1")
    for _name, _value in (
        ("latency_ms", body.latency_ms),
        ("insert_latency_ms", body.insert_latency_ms),
        ("cancel_latency_ms", body.cancel_latency_ms),
    ):
        if not math.isfinite(_value) or _value < 0 or _value > 60_000:
            raise HTTPException(
                status_code=400,
                detail=f"{_name} must be between 0 and 60000 milliseconds",
            )
    if body.imbalance_warmup_days < 0 or body.imbalance_warmup_days > 365:
        raise HTTPException(
            status_code=400,
            detail="imbalance_warmup_days must be between 0 and 365",
        )

    # Resolve cache request (may raise 400 on illegal combinations)
    resolved_cache_mode, resolved_cache_dir, cache_warnings = _resolve_cache_request(body)

    if is_l2:
        l2_manifest_path, l2_authority_path, l2_project_id = _validate_l2_api_request(body)
        strategy_name = "l2_replay"
        yaml_inline = False
        inline_yaml_path: Optional[Path] = None
        strategies_dir_for_run = None
        available_days: list[str] = []
    else:
        if not has_strategy and not has_yaml:
            raise HTTPException(
                status_code=400,
                detail="Provide either 'strategy' (name) or 'yaml_content' (inline YAML)",
            )
        if has_strategy and has_yaml:
            raise HTTPException(
                status_code=400,
                detail="Provide only one of 'strategy' or 'yaml_content', not both",
            )
        if has_strategy:
            strategy_name = body.strategy.strip()
            yaml_inline = False
            if not _strategy_exists(strategy_name):
                available = _list_strategies()
                raise HTTPException(
                    status_code=400,
                    detail=f"Strategy '{strategy_name}' not found. Available: {available}",
                )
            strategies_dir_for_run = str(_STRATEGIES_DIR)
            inline_yaml_path = None
        else:
            yaml_inline = True
            validation_content = body.yaml_content
            original_name = None
            if tracking_context is not None:
                try:
                    parsed = _yaml.safe_load(body.yaml_content)
                    if isinstance(parsed, dict) and isinstance(parsed.get('name'), str):
                        original_name = parsed['name']
                        if re.fullmatch(r'[A-Za-z0-9_-]+', original_name) is None:
                            from backend_nautilus.api.replay_tracking import _strategy_key
                            from backend_nautilus.signals.strategy_loader import (
                                reject_duplicate_evaluation_keys,
                            )
                            reject_duplicate_evaluation_keys(
                                body.yaml_content, parsed, source=original_name,
                            )
                            parsed['name'] = _strategy_key(original_name)
                            validation_content = _yaml.safe_dump(parsed, allow_unicode=True)
                except (_yaml.YAMLError, ValueError):
                    # Invalid raw YAML (including duplicate evaluation keys) is
                    # left as-is for _validate_yaml_content_static to reject.
                    pass
            validation = _validate_yaml_content_static(validation_content)
            if original_name is not None:
                validation['strategy_name'] = original_name
            if not validation["valid"]:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "message": "Invalid YAML strategy",
                        "errors": validation["errors"],
                        "warnings": validation["warnings"],
                    },
                )
            if (body.execution_mode == "nautilus_trade_fill" and body.cache_mode == "none"
                    and (body.expected_binding is not None or tracking_context is not None)):
                from backend_nautilus.signals.execution_config import parse_execution_config

                strategy_data = _yaml.safe_load(validation_content)
                if "execution" in strategy_data and parse_execution_config(strategy_data["execution"]).uses_maker_execution:
                    generator_fill_rule = "cross"
            strategy_name = validation["strategy_name"] or "inline"
            if body.generator_association is None:
                strategy_name = strategy_name.replace(" ", "_")
            inline_yaml_path = None
            strategies_dir_for_run = None
        available_days = _check_data_available(body.date_from, body.date_to)
        if not available_days:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"No aggTrades data available for range [{body.date_from}, {body.date_to}]. "
                    "Download data first with scripts/download_history.py."
                ),
            )

    # L1 (fill-fidelity R2): slippage_pct == 0 is legitimate for the compat
    # lane (fixed-slippage model with slippage explicitly disabled) but
    # silently disables the post-hoc execution haircut for nautilus_trade_fill
    # -- keep accepting 0 (don't block), but surface it loudly.
    extra_warnings: list[str] = []
    if _should_warn_zero_slippage_native(body.execution_mode, body.slippage_pct):
        extra_warnings.append(
            "execution haircut disabled (slippage_pct=0) -- VALIDATED verdicts "
            "will be execution-cost-blind"
        )

    depth_provider = None
    if body.depth_provider is not None:
        from backend.recorder.depth_l2_providers import resolve

        try:
            _, depth_provider = resolve(body.depth_provider)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # A coordinator-sealed dispatch identity makes the external spawn
    # idempotent across the post-spawn/pre-record crash window. Legacy/manual
    # runs retain their random identity.
    dispatch_id = (
        body.expected_binding.get("dispatch_id")
        if body.expected_binding is not None
        else None
    )
    if dispatch_id is not None:
        if not isinstance(dispatch_id, str) or re.fullmatch(
            r"dispatch_[0-9a-f]{32}", dispatch_id
        ) is None:
            raise HTTPException(status_code=400, detail="invalid Fresh dispatch identity")
        run_id = f"naut_{dispatch_id}"
        from backend_nautilus.api.fresh_run_artifacts import (
            FreshDispatchOrphaned,
            recover_fresh_dispatch,
        )

        active = _RUNS.get(run_id)
        try:
            if active is not None:
                recovered = recover_fresh_dispatch(
                    _RESULTS_DIR / "fresh-artifacts",
                    run_id,
                        body.expected_binding,
                        active_pid_is_alive=lambda pid: bool(
                            active.proc and (pid == 0 or active.proc.pid == pid)
                        ),
                )
            else:
                recovered = recover_fresh_dispatch(
                    _RESULTS_DIR / "fresh-artifacts", run_id, body.expected_binding
                )
        except FreshDispatchOrphaned as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if recovered is not None:
            if active is not None:
                status = active.to_status_dict()
            else:
                status = {"run_id": run_id, "status": "running", "recovered": True}
            status["fresh_artifact_dir"] = recovered["artifact_dir"]
            return status
        # Single-flight: an identical dispatch still preparing (e.g. during
        # off-loop input inspection) is joined, never overwritten.
        if active is not None and active.status not in ("done", "error", "cancelled"):
            # Join only an identical sealed binding; a dispatch id alone is not identity.
            if getattr(active, "expected_binding", None) != body.expected_binding:
                raise HTTPException(status_code=409, detail="Fresh dispatch identity conflict")
            # Wait (bounded) until the winner has prepared its artifacts so the
            # joined response honours the same contract (fresh_artifact_dir).
            for _ in range(1200):
                if getattr(active, "fresh_artifact_dir", None) is not None or active.status in ("done", "error", "cancelled"):
                    break
                await asyncio.sleep(0.05)
            joined_dir = getattr(active, "fresh_artifact_dir", None)
            if joined_dir is None:
                raise HTTPException(status_code=409, detail="Fresh dispatch still preparing; retry")
            status = active.to_status_dict()
            status["fresh_artifact_dir"] = str(joined_dir)
            return status
    else:
        run_id = f"naut_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    run = _BacktestRun(
        run_id=run_id,
        strategy=strategy_name,
        date_from=body.date_from,
        date_to=body.date_to,
        capital=body.capital,
        leverage=body.leverage,
        slippage_pct=body.slippage_pct,
        fees_pct=body.fees_pct,
        execution_mode=body.execution_mode,
        planner_mode=body.planner_mode,
        max_ticks=body.max_ticks,
        use_indicator_cache=body.use_indicator_cache,
        yaml_inline=yaml_inline,
        cache_mode=resolved_cache_mode,
        cache_dir=resolved_cache_dir,
        depth_provider=depth_provider,
        depth_profile=depth_profile_metadata(body.depth_profile, body.depth_levels),
        requested_limit_fill_rule=body.limit_fill_rule,
    )
    run.maker_fees_pct = body.maker_fees_pct
    run.expected_binding = body.expected_binding
    supersedes = None
    if tracking_context is not None:
        abandoned = threading.Event()
        def reserve_associated():
            with _GENERATOR_REPLAY_LOCK:
                if abandoned.is_set():
                    return None, None
                try:
                    existing = _find_associated_replay(tracking_context)
                except (ValueError, OSError) as exc:
                    raise HTTPException(status_code=409, detail=f"Replay deduplication unavailable: {exc}") from exc
                superseded = None
                if existing is not None:
                    if existing["status"] != "interrupted":
                        return existing, None
                    if not body.supersede_interrupted:
                        raise HTTPException(status_code=409, detail={"code": "interrupted_replay_exists", "run_id": existing["run_id"], "started_at": existing["started_at"], "message": f"Interrupted Replay {existing['run_id']} may still be running; explicit relaunch required"})
                    superseded = existing["run_id"]
                run.tracking_identity = _tracking_identity(tracking_context)
                _RUNS[run_id] = run
                _prune_runs()
                return None, superseded
        try:
            existing, supersedes = await asyncio.to_thread(reserve_associated)
        except asyncio.CancelledError:
            # Never take the scan lock on the event loop: flag the abandonment
            # (the thread then skips insertion) and drop an already-inserted
            # reservation from a worker thread.
            abandoned.set()
            def _drop_reservation():
                with _GENERATOR_REPLAY_LOCK:
                    if _RUNS.get(run_id) is run:
                        _RUNS.pop(run_id, None)
            threading.Thread(target=_drop_reservation, daemon=True).start()
            raise
        if existing is not None:
            return {**existing, "deduplicated": True}
    else:
        _RUNS[run_id] = run
        _prune_runs()

    try:
        # Fresh-bound milestone observations use the existing tracking format, but
        # are not generator associations and must not acquire promotion authority.
        if tracking_context is None and body.expected_binding is not None and has_yaml:
            tracking_context = {
                'fresh_binding_only': True, 'yaml_fingerprint': yaml_identity_fingerprint(body.yaml_content),
                'date_from': body.date_from, 'date_to': body.date_to,
                'capital': body.capital, 'leverage': body.leverage,
                'slippage_pct': body.slippage_pct, 'fees_pct': body.fees_pct,
                'execution_mode': body.execution_mode, 'cache_mode': body.cache_mode,
            }

        # Separate display identity from the filesystem/CLI key for inline names.
        from backend_nautilus.api.replay_tracking import _strategy_key
        artifact_key = _strategy_key(strategy_name) if has_yaml else strategy_name
        run.artifact_key = artifact_key
        # Preserve the existing output directory for already-valid names.
        safe_strat = artifact_key.lower() if artifact_key == strategy_name else artifact_key
        run.out_dir = _RESULTS_DIR / f"nautilus_{run_id}_{safe_strat}"
        if depth_provider is not None:
            from backend.recorder.depth_l2_providers import require_external_output

            try:
                require_external_output(run.out_dir)
                require_external_output(_LOGS_DIR)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        run.out_dir.mkdir(parents=True, exist_ok=True)

        # For inline mode: write YAML to a file named after the strategy inside the output dir.
        # The CLI _find_strategy_file() looks for {strategy_name}.yaml in strategies_dir.
        if has_yaml:
            inline_yaml_path = run.out_dir / f"{artifact_key}.yaml"
            inline_yaml_path.write_text(body.yaml_content, encoding="utf-8")
            strategies_dir_for_run = str(run.out_dir)

        if tracking_context is not None:
            from backend_nautilus.api import replay_tracking
            from backend_nautilus.api.replay_input_evidence import inspect_inputs
            tracking_context["input_availability"] = await asyncio.to_thread(inspect_inputs, _DATA_DIR, body.date_from, body.date_to)
            # The run may have been deleted/cancelled while inspection ran off-loop.
            if _RUNS.get(run_id) is not run or run.status == "cancelled":
                raise HTTPException(status_code=409, detail="Replay launch cancelled before start")
            try:
                if tracking_context.get("fresh_binding_only"):
                    _archive_stale_fresh_tracking(run_id)
                replay_tracking.create(_tracking_root(), run_id, tracking_context, run.out_dir, strategy_name, supersedes=supersedes, artifact_key=artifact_key)
            except (OSError, ValueError) as exc:
                if _RUNS.get(run_id) is run:
                    _RUNS.pop(run_id, None)
                raise HTTPException(status_code=409, detail=f"Cannot persist replay tracking: {exc}") from exc

        # Log file
        _LOGS_DIR.mkdir(exist_ok=True)
        run.log_path = _LOGS_DIR / f"nautilus_{run_id}.log"

        # Build subprocess command
        nautilus_python = _resolve_nautilus_python()
        if is_l2:
            # The CLI validates the files into one exact ValidatedL2Context. The API
            # owns only the argv projection and must not select strategy/data/engine.
            cmd = [
                nautilus_python,
                str(_CLI_SCRIPT),
                "--execution-mode", "nautilus_l2_fill",
                "--l2-manifest-path", l2_manifest_path,
                "--l2-authority-path", l2_authority_path,
                "--l2-project-id", l2_project_id,
                "--output", str(run.out_dir),
                "--progress",
            ]
        else:
            cmd = [
                nautilus_python,
                str(_CLI_SCRIPT),
                "--strategy", artifact_key,
                "--strategies-dir", strategies_dir_for_run,
                "--from", body.date_from,
                "--to", body.date_to,
                "--capital", str(body.capital),
                "--leverage", str(body.leverage),
                "--slippage-pct", str(body.slippage_pct),
                "--fees-pct", str(body.fees_pct),
                "--maker-fees-pct", str(body.maker_fees_pct),
                "--execution-mode", body.execution_mode,
                "--planner-mode", body.planner_mode,
                "--data-dir", str(_DATA_DIR),
                "--output", str(run.out_dir),
                "--progress",
            ]
            if body.depth_provider is not None:
                cmd.extend(["--depth-provider", body.depth_provider])
            if body.depth_profile is not None:
                cmd.extend(["--l2-depth-profile", body.depth_profile])
            if body.depth_levels is not None:
                cmd.extend(["--l2-depth-levels", str(body.depth_levels)])
            if body.signal_start is not None:
                cmd.extend(["--signal-start", body.signal_start])
            if body.max_ticks is not None:
                cmd.extend(["--max-ticks", str(body.max_ticks)])
            if resolved_cache_mode == "nautilus_native":
                cmd.append("--use-nautilus-cache")
                if resolved_cache_dir:
                    cmd.extend(["--cache-dir", resolved_cache_dir])
            if body.legacy_bar_exits:
                cmd.append("--legacy-bar-exits")
            # Latency is modelled on the fresh replay venue only; the Cribado cache
            # has no venue to delay, so passing it there would be a silent no-op.
            if resolved_cache_mode != "nautilus_native":
                if body.latency_ms > 0:
                    cmd.extend(["--latency-ms", str(body.latency_ms)])
                if body.insert_latency_ms > 0:
                    cmd.extend(["--insert-latency-ms", str(body.insert_latency_ms)])
                if body.cancel_latency_ms > 0:
                    cmd.extend(["--cancel-latency-ms", str(body.cancel_latency_ms)])
            if body.imbalance_warmup_days > 0:
                cmd.extend(["--imbalance-warmup-days", str(body.imbalance_warmup_days)])
            if body.parity_report:
                cmd.append("--parity-report")
            fill_rule = body.limit_fill_rule or generator_fill_rule
            if fill_rule is not None:
                cmd.extend(["--limit-fill-rule", fill_rule])
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

        fresh_artifact_dir = None
        fresh_started_at_ns = time.time_ns()
        if body.expected_binding is not None:
            from backend_nautilus.api.fresh_run_artifacts import prepare_fresh_artifacts

            fresh_artifact_dir = prepare_fresh_artifacts(
                result_root=_RESULTS_DIR / "fresh-artifacts",
                nautilus_run_id=run_id,
                expected_binding=body.expected_binding,
                yaml_content=body.yaml_content or "",
                argv=cmd,
                process_identity={"pid": 0, "started_at_ns": fresh_started_at_ns},
            )
            run.fresh_artifact_dir = fresh_artifact_dir
            env["RTB_FRESH_ARTIFACT_DIR"] = str(fresh_artifact_dir)
            env["RTB_FRESH_STARTED_AT_NS"] = str(fresh_started_at_ns)
            if body.expected_binding.get("purpose") == "BOUNDED_EXECUTABILITY_FIDELITY":
                env["RTB_FRESH_GENERATION_ID"] = str(body.expected_binding["generation_id"])

        try:
            fh = open(run.log_path, "w", encoding="utf-8", buffering=1)
            proc = subprocess.Popen(
                cmd,
                cwd=str(_PROJECT_ROOT),
                stdout=fh,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0),
            )
        except Exception as exc:
            if fresh_artifact_dir is not None:
                from backend_nautilus.api.fresh_run_artifacts import mark_fresh_launch_failed

                mark_fresh_launch_failed(fresh_artifact_dir, error=str(exc))
            run.status = "error"
            run.status_message = "Failed"
            run.error_msg = f"Failed to launch subprocess: {exc}"
            run.finished_at = time.time()
            if tracking_context is not None:
                _finish_replay_tracking(run_id, "error")
            raise HTTPException(status_code=500, detail=str(exc))

    except BaseException:
        # Never leave a queued ghost that joiners/dedup would wait on forever.
        # (A spawn failure already recorded a visible 'error' run; keep it.)
        if run.proc is None and run.status not in ("done", "error", "cancelled"):
            run.status = "error"
            run.status_message = "Failed"
            run.error_msg = run.error_msg or "Launch aborted before start"
            run.finished_at = time.time()
            if _RUNS.get(run_id) is run:
                _RUNS.pop(run_id, None)
        raise
    run.proc = proc
    run.started_at = time.time()
    run.status = "running"
    run.status_message = "Running"

    total_days = len(available_days)

    # The watcher cannot be owned by the current asyncio loop: this route is
    # also composed by short-lived ``asyncio.run`` CLIs.
    def _watch(rc: int) -> None:
        try:
            run.finished_at = time.time()
            if run.status == "cancelled":
                run.status_message = "Cancelled"
            elif rc == 0:
                run.status = "done"
                run.progress_pct = 100.0
                run.status_message = "Completed"
            else:
                run.status = "error"
                run.status_message = "Failed"
                # Try to surface the last error line from log
                if run.log_path and run.log_path.exists():
                    try:
                        with open(run.log_path, "r", encoding="utf-8", errors="replace") as lfh:
                            lines = [l.rstrip() for l in lfh.readlines() if l.strip()]
                        last_lines = "\n".join(lines[-5:])
                        run.error_msg = f"Exit code {rc}. Last log:\n{last_lines}"
                    except Exception:
                        run.error_msg = f"Subprocess exited with code {rc}"
                else:
                    run.error_msg = f"Subprocess exited with code {rc}"
        except Exception as exc:
            run.status = "error"
            run.status_message = "Failed"
            run.error_msg = str(exc)
            run.finished_at = time.time()
        finally:
            if tracking_context is not None:
                _finish_replay_tracking(run_id, run.status)
            completion_path = (
                Path(fresh_artifact_dir) / "completion.json"
                if fresh_artifact_dir is not None
                else None
            )
            if fresh_artifact_dir is not None and not completion_path.is_file():
                from backend_nautilus.api.fresh_run_artifacts import (
                    finalize_fresh_artifacts,
                )

                metrics: dict[str, Any] = {}
                try:
                    metrics = json.loads((run.out_dir / "metrics.json").read_text(encoding="utf-8"))
                except Exception:
                    metrics = {"result_class": "ERROR", "artifact_error": "metrics unavailable"}
                fidelity_path = Path(os.environ.get(
                    "RTB_FIDELITY_GATES_SUMMARY", _PROJECT_ROOT / "fidelity_gates_summary.json"
                ))
                fidelity_hash = (
                    hashlib.sha256(fidelity_path.read_bytes()).hexdigest()
                    if fidelity_path.is_file() else ""
                )
                expected_hash = str(body.expected_binding.get("fidelity_gate_sha256", ""))
                finalize_fresh_artifacts(
                    fresh_artifact_dir,
                    status="done" if run.status == "done" else run.status,
                    metrics=metrics,
                    fidelity_gate={
                        "sha256": fidelity_hash,
                        "status": "passed" if fidelity_hash == expected_hash else "failed",
                    },
                    process_identity={"pid": proc.pid, "started_at_ns": fresh_started_at_ns},
                )
            try:
                fh.close()
            except Exception:
                pass

    # Snapshot the launch response before a fast child can complete in the watcher.
    # POST /run promises a successful spawn as running; terminal state is polled.
    status_dict = run.to_status_dict()
    _start_process_watcher(proc, _watch, name=f"nautilus-watch-{run_id}")

    logger.info(
        "Nautilus backtest run %s started: strategy=%s inline=%s %s→%s pid=%s",
        run_id, strategy_name, yaml_inline, body.date_from, body.date_to, proc.pid,
    )
    for _w in extra_warnings:
        logger.warning("Nautilus backtest run %s: %s", run_id, _w)

    if fresh_artifact_dir is not None:
        status_dict["fresh_artifact_dir"] = str(fresh_artifact_dir)
    if is_l2:
        status_dict["l2_audit_artifact"] = {
            "path": str(run.out_dir / "metrics.json"),
            "execution_mode": "nautilus_l2_fill",
            "nested_key": "l2_experimental_audit",
        }
    if supersedes is not None:
        status_dict["supersedes"] = supersedes
    status_dict["available_days"] = available_days
    if cache_warnings:
        status_dict["warnings"] = cache_warnings
        response.headers["Deprecation"] = "true"
    if extra_warnings:
        status_dict["warnings"] = status_dict.get("warnings", []) + extra_warnings
    return status_dict


def _recover_generator_replay(run_id: str) -> Optional[_BacktestRun]:
    from backend_nautilus.api import replay_tracking
    record = replay_tracking.load(_tracking_root(), run_id)
    if record is None:
        return None
    context = record["context"]
    required = ("date_from", "date_to", "capital", "leverage", "slippage_pct", "fees_pct", "execution_mode", "cache_mode", "yaml_fingerprint")
    if any(key not in context for key in required):
        raise replay_tracking.TrackingError("incomplete replay context")
    try:
        yaml_path = record["output_path"] / f"{record.get('artifact_key', record['strategy'])}.yaml"
        if yaml_path.is_symlink() or yaml_identity_fingerprint(yaml_path.read_text(encoding="utf-8")) != context["yaml_fingerprint"]:
            raise replay_tracking.TrackingError("replay YAML identity mismatch")
        run = _BacktestRun(run_id, record["strategy"], context["date_from"], context["date_to"], context["capital"], context["leverage"], context["slippage_pct"], context["fees_pct"], execution_mode=context["execution_mode"], cache_mode=context["cache_mode"], yaml_inline=True)
        run.maker_fees_pct = context.get("maker_fees_pct")
    except (OSError, TypeError, KeyError) as exc:
        raise replay_tracking.TrackingError("invalid replay context") from exc
    run.out_dir = record["output_path"]
    run.artifact_key = record.get('artifact_key', record['strategy'])
    run.status = record["status"]
    run.status_message = "Interrupted or unknown after restart" if run.status == "interrupted" else run.status.title()
    return run


def _lookup_run(run_id: str) -> Optional[_BacktestRun]:
    active = _RUNS.get(run_id)
    if active is not None:
        return active
    if re.fullmatch(r"naut_[A-Za-z0-9_-]+", run_id) is None:
        return None
    return _recover_generator_replay(run_id)


def _get_generator_storage():
    from backend.api.generator_routes import _get_storage
    return _get_storage()


@router.get("/runs/{run_id}/generator-association")
async def get_replay_association(run_id: str, strategy_id: int, generator_run_id: str) -> dict:
    from backend_nautilus.api import replay_tracking
    try:
        record = replay_tracking.load(_tracking_root(), run_id)
        if record is None:
            raise HTTPException(status_code=404, detail="generator replay tracking not found")
        context = record["context"]
        if context.get("strategy_id") != strategy_id or context.get("generator_run_id") != generator_run_id:
            raise HTTPException(status_code=409, detail="generator association mismatch")
        run = _recover_generator_replay(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="generator replay tracking not found")
        storage = _get_generator_storage()
        row = await storage.get_strategy_by_id(strategy_id)
        config = await storage.get_run_config_dict(generator_run_id)
        from backend.api.generator_routes import _full_replay_window
        full_from, full_to = _full_replay_window(config)
        from backend.generator.replay_approval import ReplayApprovalError, run_economics
        try:
            economics, _ = run_economics(config)
        except (ReplayApprovalError, TypeError, OverflowError) as exc:
            raise HTTPException(status_code=409, detail=f"invalid generator economics: {exc}") from exc
        if any(context.get(key) != value for key, value in economics.items()):
            raise HTTPException(status_code=409, detail="generator replay economics mismatch")
        if (not row or row.get("run_id") != generator_run_id
                or yaml_identity_fingerprint(row.get("yaml_content") or "") != context.get("yaml_fingerprint")
                or full_from != context.get("date_from")
                or full_to != context.get("date_to")
                or (config.get("initial_capital") if config.get("initial_capital") is not None else 500) != context.get("capital")
                or (config.get("leverage") if config.get("leverage") is not None else 5) != context.get("leverage")
                or context.get("execution_mode") != "nautilus_trade_fill" or context.get("cache_mode") != "none"):
            raise HTTPException(status_code=409, detail="generator replay context mismatch")
        return {"run_id": run_id, "context": context, "status": run.status}
    except replay_tracking.TrackingError as exc:
        raise HTTPException(status_code=409, detail=f"Replay tracking unavailable: {exc}") from exc


def _run_input_availability(run: _BacktestRun) -> dict:
    from backend_nautilus.api.replay_input_evidence import describe_inputs
    from backend_nautilus.api import replay_tracking
    fallback = describe_inputs(run.date_from, run.date_to)
    try:
        tracking = replay_tracking.load(_tracking_root(), run.run_id)
        return tracking["context"].get("input_availability", fallback) if tracking else fallback
    except (ValueError, OSError):
        return fallback


@router.get("/runs/{run_id}/status")
async def get_run_status(run_id: str, response: Response) -> dict:
    """Poll status for a run. Includes log_tail for progress display."""
    from backend_nautilus.api.replay_tracking import TrackingError
    try:
        run = _lookup_run(run_id)
    except TrackingError as exc:
        raise HTTPException(status_code=409, detail=f"Replay tracking unavailable: {exc}") from exc
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")

    # Update progress estimate while running
    if run.status == "running" and run.log_path:
        dt_from = _parse_date(run.date_from)
        dt_to = _parse_date(run.date_to)
        total = (dt_to - dt_from).days + 1 if dt_from and dt_to else 1
        run.progress_pct, run.status_message = _parse_progress_from_log(run.log_path, total)

    out = run.to_status_dict()
    out["input_availability"] = _run_input_availability(run)

    # Attach log tail
    if run.log_path and run.log_path.exists():
        try:
            lines = _read_log_tail(run.log_path).splitlines(keepends=True)
            out["log_tail"] = "".join(lines[-30:])
        except Exception as exc:
            out["log_tail"] = f"[error reading log: {exc}]"
    else:
        out["log_tail"] = ""

    return out


def yaml_identity_fingerprint(yaml_text: str) -> Optional[str]:
    """Stable identity hash of a strategy YAML, robust to formatting differences.

    Parses to a dict and hashes a canonical (sorted-keys) JSON serialization, so
    whitespace / key-order / re-serialization differences do NOT change the
    fingerprint (avoids false-negatives when the same strategy is compared across
    the screening row's stored yaml_content and the fresh run's written YAML file).
    Returns None if the YAML is empty or unparseable.
    """
    if not yaml_text or not yaml_text.strip():
        return None
    try:
        import hashlib
        import json as _json
        import yaml as _yaml

        data = _yaml.safe_load(yaml_text)
        if data is None:
            return None
        canonical = _json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    except Exception:
        return None


def get_run_replay_evidence(run_id: str) -> Optional[dict]:
    """Return one verified receipt snapshot for the Generator approval gate.

    Raw verified buffers are parsed here and never returned. Unlike _json_safe,
    JSON parsing preserves legitimate infinite profit factors. Invalid or
    unavailable evidence returns None, so the caller fails closed.
    """
    try:
        from backend_nautilus.api import replay_tracking
        record = replay_tracking.load(_tracking_root(), run_id, materialize=True)
        if not record or record['status'] != 'done' or record['context'].get('fresh_binding_only'):
            return None
        artifacts = record['artifact_bytes']
        yaml_name = f"{record.get('artifact_key', record['strategy'])}.yaml"
        if yaml_identity_fingerprint(artifacts[yaml_name].decode('utf-8')) != record['context'].get('yaml_fingerprint'):
            return None
        metrics = json.loads(artifacts['metrics.json'])
        equity_curve = json.loads(artifacts['equity.json'])
        trades = json.loads(artifacts['trades.json'])
    except (ValueError, OSError, KeyError, TypeError, UnicodeError):
        return None
    if not isinstance(metrics, dict) or not isinstance(equity_curve, list) or not isinstance(trades, list):
        return None
    return {
        "run_id": record['run_id'],
        "strategy": record['strategy'],
        "artifact_key": record.get('artifact_key', record['strategy']),
        "status": record['status'],
        "context": record['context'],
        "result_class": metrics.get('result_class'),
        "metrics": metrics,
        "equity_curve": equity_curve,
        "trades": trades,
    }


def get_run_validation_state(run_id: str) -> Optional[dict]:
    """Return the validation-relevant state of a run, or None if not found.

    Used for diagnostics only, not as promotion authority. Reads result_class
    from metrics.json on disk (same as GET /result) rather
    than caching it on the in-memory run object, since result_class is only
    written to disk after the backtest subprocess finishes.

    Returns:
        {status, cache_mode, execution_mode, result_class, strategy,
         yaml_fingerprint} or None if the run_id is unknown (e.g. evicted by
        _prune_runs or after a restart — _RUNS does not survive process restarts).
        yaml_fingerprint is the identity hash of the YAML the run actually executed
        (read from the inline YAML file the run wrote to out_dir, when available),
        used by the promotion identity gate to verify the run corresponds to the
        strategy being promoted. None when the run ran a named strategy (no inline
        YAML) or the file is unavailable.
    """
    recovered = run_id not in _RUNS
    try:
        run = _lookup_run(run_id)
    except (ValueError, OSError):
        return None
    if run is None or (recovered and run.status != "done"):
        return None
    if recovered:
        from backend_nautilus.api import replay_tracking
        try:
            record = replay_tracking.load(_tracking_root(), run_id)
            if record and record['context'].get('fresh_binding_only'):
                return None
        except (ValueError, OSError):
            return None

    result_class = None
    if run.status == "done":
        try:
            result = _load_result(run)
            metrics = result.get("metrics") or {}
            result_class = metrics.get("result_class")
        except Exception:
            # Result files missing/corrupt — treat as unverifiable, not VALIDATED.
            result_class = None

    # Identity: fingerprint the YAML this run actually executed. Inline runs (the
    # "Validate fresh" flow) write {strategy_name}.yaml into out_dir before launch.
    yaml_fingerprint = None
    if run.out_dir is not None:
        try:
            inline_path = run.out_dir / f"{getattr(run, 'artifact_key', run.strategy)}.yaml"
            if inline_path.is_file():
                yaml_fingerprint = yaml_identity_fingerprint(
                    inline_path.read_text(encoding="utf-8")
                )
        except Exception:
            yaml_fingerprint = None

    return {
        "status": run.status,
        "cache_mode": run.cache_mode,
        "execution_mode": run.execution_mode,
        "result_class": result_class,
        "recovered": recovered,
        "strategy": run.strategy,
        "yaml_fingerprint": yaml_fingerprint,
        # Date window the run actually executed — used by the promotion window gate to
        # verify the fresh replay validated the SAME period the screening was run on.
        "date_from": run.date_from,
        "date_to": run.date_to,
        "capital": run.capital,
        "leverage": run.leverage,
        "slippage_pct": run.slippage_pct,
        "fees_pct": run.fees_pct,
        "maker_fees_pct": getattr(run, "maker_fees_pct", None),
    }


@router.get("/runs/{run_id}/result")
async def get_run_result(run_id: str, response: Response) -> dict:
    """Return full result (trades, metrics, equity_curve, report_text).

    404 if not found. 409 if run is not yet done.
    """
    from backend_nautilus.api.replay_tracking import TrackingError
    try:
        run = _lookup_run(run_id)
    except TrackingError as exc:
        raise HTTPException(status_code=409, detail=f"Replay tracking unavailable: {exc}") from exc
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")
    if run.status != "done":
        raise HTTPException(
            status_code=409,
            detail=f"Run is not yet done (status={run.status}). Poll /status first.",
        )
    try:
        result = _load_result(run)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to load result: {exc}")

    metrics = result.get("metrics") or {}
    actor_plan = metrics.get("actor_plan")
    cache_stats = metrics.get("cache_stats")
    execution_mode = metrics.get("execution_mode", run.execution_mode)
    result_class = metrics.get("result_class")
    gate_status = metrics.get("gate_status")
    gate_metadata = metrics.get("gate_metadata")
    cache_source = metrics.get("cache_source")

    # Normalize cache_source: None, "", and "none" → null
    if cache_source in (None, "", "none"):
        cache_source = None

    out = {
        "input_availability": _run_input_availability(run),
        "run_id": run_id,
        "strategy": run.strategy,
        "date_from": run.date_from,
        "date_to": run.date_to,
        "execution_mode": execution_mode,
        "validation_status": metrics.get("validation_status"),
        "result_class": result_class,
        "gate_status": gate_status,
        "gate_metadata": gate_metadata,
        "cache_source": cache_source,
        "cache_mode": run.cache_mode,
        "cache_dir": run.cache_dir,
        "actor_plan": actor_plan,
        "cache_stats": cache_stats,
        **run.limit_fill_request_metadata(),
        **result,
    }
    return out


@router.get("/runs")
async def list_runs() -> list[dict]:
    """List all runs (active + recent), newest first."""
    runs = sorted(_RUNS.values(), key=lambda r: r.started_at or 0, reverse=True)
    return [r.to_status_dict() for r in runs]


@router.delete("/runs/{run_id}")
async def delete_run(run_id: str) -> dict:
    """Cancel if running, then remove from in-memory store.

    Output files in results/ are NOT deleted (caller can clean up manually).
    """
    run = _RUNS.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")

    if run.proc and run.status == "running":
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(run.proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                run.proc.terminate()
            run.status = "cancelled"
            run.finished_at = time.time()
            logger.info("Nautilus run %s cancelled (SIGTERM)", run_id)
        except Exception as exc:
            logger.warning("Error cancelling run %s: %s", run_id, exc)

    if run.proc is None and run.status not in ("done", "error", "cancelled"):
        run.status = "cancelled"
        run.finished_at = time.time()
    _RUNS.pop(run_id, None)
    return {"deleted": run_id}


@router.get("/data-range")
async def get_data_range() -> dict:
    """Report which aggTrades days exist on disk.

    Returns the full day list, not just min/max: the archive can have internal
    holes, and a UI that clamps a date picker to [min, max] would happily let
    the user select a gap and only discover it after a wasted replay.
    """
    agg_dir = _DATA_DIR / "btcusdt" / "aggTrades"
    if not agg_dir.is_dir():
        return {"min_date": None, "max_date": None, "available_days": 0, "days": []}

    pattern = re.compile(r"^(\d{4}-\d{2}-\d{2})\.parquet$")
    try:
        entries = list(agg_dir.iterdir())
    except OSError:
        # FIX-1d: a permission/symlink error must not 500 the endpoint — return the
        # empty shape so the frontend treats coverage as unknown, not silently clean.
        return {"min_date": None, "max_date": None, "available_days": 0, "days": []}
    days = sorted(m.group(1) for m in (pattern.match(f.name) for f in entries) if m)
    if not days:
        return {"min_date": None, "max_date": None, "available_days": 0, "days": []}

    return {
        "min_date": days[0],
        "max_date": days[-1],
        "available_days": len(days),
        "days": days,
    }


@router.get("/strategies")
async def list_strategies() -> dict:
    """List available strategies for the dropdown."""
    return {"strategies": _list_strategies()}
