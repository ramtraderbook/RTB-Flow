"""Canonical Nautilus-native indicator cache contract.

The cache stores event-time registry snapshots captured from Nautilus actors and
replays them for SCREENING-only strategy evaluation.  It is intentionally
physically separate from the legacy indicator cache and validates the full cache
key before any cached data is used.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import pickle
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)


CACHE_SCHEMA_VERSION = 1
CACHE_SOURCE_NAUTILUS_NATIVE = "nautilus_native"
CACHE_DIR_DEFAULT = Path("data/nautilus_indicator_cache/btcusdt_precise")
SCREENING_USAGE_MARKER = "SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED"
DEFAULT_ACTOR_PLAN_METADATA: dict[str, Any] = {
    "runtime_plan": "full_canonical",
    "plan_source": "actor_planner.full_actor_plan",
    "plan": {"actors": "all"},
}


def default_actor_plan_metadata() -> dict[str, Any]:
    """Return deterministic metadata for the canonical full actor plan."""
    try:
        from backend_nautilus.backtest.actor_planner import full_actor_plan

        return {
            "runtime_plan": "full_canonical",
            "plan_source": "actor_planner.full_actor_plan",
            "plan": full_actor_plan().to_metadata(),
        }
    except Exception:
        return dict(DEFAULT_ACTOR_PLAN_METADATA)


class CacheContractError(RuntimeError):
    """Base class for Nautilus-native cache contract failures."""


class CacheMissError(CacheContractError):
    """Requested Nautilus-native cache coverage is missing."""


class CacheStaleError(CacheContractError):
    """A cache artifact exists but its strict key/schema/source is stale."""


class CacheInvalidSnapshotError(CacheContractError):
    """A cache artifact cannot drive strategy evaluation boundaries."""


@dataclass(frozen=True)
class CacheContext:
    """Resolved key context shared by builder and evaluator."""

    symbol: str
    code_hash: str
    actor_plan_hash: str
    execution_mode: str
    actor_plan: dict[str, Any] = field(default_factory=default_actor_plan_metadata)


def _code_hash(indicator_dirs: list[Path]) -> str:
    """Compute a stable hash of indicator source code for cache invalidation."""
    hasher = hashlib.md5()
    for directory in indicator_dirs:
        if not directory.exists():
            continue
        for py_file in sorted(directory.rglob("*.py")):
            hasher.update(py_file.read_bytes())
    return hasher.hexdigest()[:16]


def _compute_hash_for_backend_nautilus() -> str:
    """Compute code hash from cache-relevant Nautilus indicator actors."""
    project_root = Path(__file__).resolve().parent.parent.parent
    return _code_hash([
        project_root / "backend_nautilus" / "indicators" / "general",
        project_root / "backend_nautilus" / "indicators" / "orderflow",
        project_root / "backend_nautilus" / "indicators" / "technical",
    ])


def actor_plan_hash(actor_plan: dict[str, Any] | None = None) -> str:
    """Return deterministic short hash for actor-plan metadata."""
    payload = actor_plan if actor_plan is not None else default_actor_plan_metadata()
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def default_actor_plan_hash() -> str:
    """Hash for the Slice A full canonical Nautilus cache actor plan."""
    return actor_plan_hash(default_actor_plan_metadata())


def resolve_nautilus_cache_context(
    *,
    symbol: str = "btcusdt",
    execution_mode: str = "compat_fixed_slippage",
    actor_plan: dict[str, Any] | None = None,
    code_hash: str | None = None,
) -> CacheContext:
    """Resolve deterministic cache key context for builder/evaluator defaults."""
    metadata = actor_plan if actor_plan is not None else default_actor_plan_metadata()
    return CacheContext(
        symbol=symbol.upper(),
        code_hash=code_hash or _compute_hash_for_backend_nautilus(),
        actor_plan_hash=actor_plan_hash(metadata),
        execution_mode=execution_mode,
        actor_plan=dict(metadata),
    )


@dataclass(frozen=True)
class CacheKey:
    """Unique cache key for one UTC day and execution context."""

    date: str
    symbol: str
    code_hash: str
    actor_plan_hash: str
    execution_mode: str

    def file_name(self) -> str:
        safe_symbol = self.symbol.upper()
        safe_mode = self.execution_mode.replace("/", "_")
        return f"{self.date}__{safe_symbol}__{self.code_hash}__{self.actor_plan_hash}__{safe_mode}.pkl.gz"


@dataclass
class RegistrySnapshot:
    """Point-in-time snapshot of indicator values at a strategy boundary."""

    timestamp_ms: int
    values: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DayCache:
    """Cached indicator stream for a single trading day."""

    key: CacheKey
    snapshots: list[RegistrySnapshot]
    total_ticks: int = 0
    timeframes: list[str] = field(default_factory=lambda: ["5m", "15m", "1h", "4h", "1D"])
    metadata: dict[str, Any] = field(default_factory=dict)


class CacheWriter:
    """Captures registry snapshots during a live backtest replay."""

    def __init__(self, registry: Any):
        self._registry = registry
        self._snapshots: list[RegistrySnapshot] = []

    def snapshot(self, timestamp_ms: int) -> None:
        """Capture all indicator values from the registry at this timestamp.

        Shallow copy (dict(registry._values)) is safe here: the registry
        replaces its internal dict reference on every write rather than
        mutating values in-place, so each snapshot captures a distinct set
        of value objects. A blanket deepcopy would be unnecessarily expensive
        (~900+ keys x N bar-close snapshots) with no correctness benefit.
        S5 WON'T-FIX (confirmed 2026-06-15).
        """
        values: dict[str, Any] = {}
        if hasattr(self._registry, "_values"):
            values = dict(self._registry._values)
        elif hasattr(self._registry, "_store"):
            values = dict(self._registry._store)
        elif hasattr(self._registry, "get_all"):
            values = self._registry.get_all()

        self._snapshots.append(RegistrySnapshot(
            timestamp_ms=timestamp_ms,
            values=values,
            metadata={"snapshot_time_ms": timestamp_ms, "boundary": "5m_bar_close"},
        ))

    @property
    def snapshots(self) -> list[RegistrySnapshot]:
        return self._snapshots

    def clear(self) -> None:
        self._snapshots.clear()


class CacheStorage:
    """File-based storage for canonical Nautilus-native cache artifacts."""

    def __init__(self, cache_dir: Path = CACHE_DIR_DEFAULT):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _legacy_path_for(self, date: str) -> Path:
        return self.cache_dir / f"{date}.pkl.gz"

    def _path_for(self, key: CacheKey) -> Path:
        return self.cache_dir / key.file_name()

    def exists(self, key: CacheKey) -> bool:
        """Return True only for exact canonical Nautilus-native artifacts."""
        return self._path_for(key).exists()

    def save(self, day_cache: DayCache) -> None:
        """Save a day's cache to the strict canonical schema."""
        metadata = dict(day_cache.metadata)
        metadata.setdefault("cache_schema_version", CACHE_SCHEMA_VERSION)
        metadata.setdefault("source", CACHE_SOURCE_NAUTILUS_NATIVE)
        metadata.setdefault("snapshot_boundary", "5m_bar_close")
        metadata.setdefault("actor_plan", default_actor_plan_metadata())
        data = {
            "schema_version": CACHE_SCHEMA_VERSION,
            "source": CACHE_SOURCE_NAUTILUS_NATIVE,
            "key": {
                "date": day_cache.key.date,
                "symbol": day_cache.key.symbol.upper(),
                "code_hash": day_cache.key.code_hash,
                "actor_plan_hash": day_cache.key.actor_plan_hash,
                "execution_mode": day_cache.key.execution_mode,
            },
            "metadata": metadata,
            "snapshots": [(s.timestamp_ms, s.values, s.metadata) for s in day_cache.snapshots],
            "total_ticks": day_cache.total_ticks,
            "timeframes": day_cache.timeframes,
        }
        path = self._path_for(day_cache.key)
        with gzip.open(str(path), "wb") as f:
            pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)

    def save_empty(self, key: CacheKey) -> None:
        self.save(DayCache(key=key, snapshots=[], total_ticks=0))

    def _candidate_paths_for_date(self, key: CacheKey) -> list[Path]:
        date_prefix = f"{key.date}__{key.symbol.upper()}__"
        return sorted(self.cache_dir.glob(f"{date_prefix}*.pkl.gz"))

    def _read_raw(self, path: Path) -> dict[str, Any]:
        with gzip.open(str(path), "rb") as f:
            return pickle.load(f)

    def _raw_key(self, data: dict[str, Any], fallback: CacheKey) -> CacheKey:
        raw = data.get("key") or {
            "date": data.get("date", fallback.date),
            "symbol": data.get("symbol", fallback.symbol),
            "code_hash": data.get("code_hash", ""),
            "actor_plan_hash": data.get("actor_plan_hash", ""),
            "execution_mode": data.get("execution_mode", fallback.execution_mode),
        }
        return CacheKey(**raw)

    def _stale_fields(self, requested: CacheKey, found: CacheKey) -> list[str]:
        checks = {
            "date": (requested.date, found.date),
            "symbol": (requested.symbol.upper(), found.symbol.upper()),
            "code_hash": (requested.code_hash, found.code_hash),
            "actor_plan_hash": (requested.actor_plan_hash, found.actor_plan_hash),
            "execution_mode": (requested.execution_mode, found.execution_mode),
        }
        return [name for name, (expected, actual) in checks.items() if expected != actual]

    def _stale_message(self, requested: CacheKey, found: CacheKey, fields: list[str]) -> str:
        return (
            "Stale cache artifact rejected for nautilus_native: "
            f"date={requested.date} cache_dir={self.cache_dir} stale_fields={fields} "
            f"expected={{symbol:{requested.symbol.upper()}, code_hash:{requested.code_hash}, "
            f"actor_plan_hash:{requested.actor_plan_hash}, execution_mode:{requested.execution_mode}}} "
            f"found={{date:{found.date}, symbol:{found.symbol.upper()}, code_hash:{found.code_hash}, "
            f"actor_plan_hash:{found.actor_plan_hash}, execution_mode:{found.execution_mode}}}"
        )

    def _warn_stale(self, requested: CacheKey, found: CacheKey) -> None:
        _log.warning("%s", self._stale_message(requested, found, self._stale_fields(requested, found)))

    def _build_day_cache(self, data: dict[str, Any], stored_key: CacheKey) -> DayCache:
        snapshots = [
            RegistrySnapshot(int(ts), dict(vals or {}), dict(meta or {}))
            for ts, vals, meta in data.get("snapshots", [])
        ]
        return DayCache(
            key=stored_key,
            snapshots=snapshots,
            total_ticks=int(data.get("total_ticks", 0) or 0),
            timeframes=data.get("timeframes", ["5m", "15m", "1h", "4h", "1D"]),
            metadata=dict(data.get("metadata") or {}),
        )

    def load(self, key: CacheKey) -> DayCache | None:
        """Load a canonical artifact, returning None for missing/stale cache."""
        path = self._path_for(key)
        if not path.exists():
            candidates = self._candidate_paths_for_date(key)
            if candidates:
                found = self._raw_key(self._read_raw(candidates[0]), key)
                self._warn_stale(key, found)
            return None

        data = self._read_raw(path)
        stored_key = self._raw_key(data, key)
        stale = self._stale_fields(key, stored_key)
        if stale:
            self._warn_stale(key, stored_key)
            return None
        return self._build_day_cache(data, stored_key)

    def load_strict(self, key: CacheKey) -> DayCache:
        """Load and validate one day, raising named cache-contract errors."""
        path = self._path_for(key)
        if not path.exists():
            candidates = self._candidate_paths_for_date(key)
            if candidates:
                found = self._raw_key(self._read_raw(candidates[0]), key)
                raise CacheStaleError(self._stale_message(key, found, self._stale_fields(key, found)))
            raise CacheMissError(
                "Missing nautilus_native cache artifact: "
                f"cache_dir={self.cache_dir} requested_date={key.date} "
                f"symbol={key.symbol.upper()} execution_mode={key.execution_mode}"
            )

        data = self._read_raw(path)
        stored_key = self._raw_key(data, key)
        stale = self._stale_fields(key, stored_key)
        if stale:
            raise CacheStaleError(self._stale_message(key, stored_key, stale))
        if data.get("schema_version") != CACHE_SCHEMA_VERSION:
            raise CacheStaleError(
                f"Stale nautilus_native cache schema for {key.date}: "
                f"cache_dir={self.cache_dir} expected_schema={CACHE_SCHEMA_VERSION} "
                f"found_schema={data.get('schema_version')} stale_fields=['schema_version']"
            )
        if data.get("source") != CACHE_SOURCE_NAUTILUS_NATIVE:
            raise CacheStaleError(
                f"Stale cache source for {key.date}: cache_dir={self.cache_dir} "
                f"expected_source={CACHE_SOURCE_NAUTILUS_NATIVE} found_source={data.get('source')} "
                "stale_fields=['source']"
            )

        day = self._build_day_cache(data, stored_key)
        self._validate_snapshots(day)
        return day

    def _validate_snapshots(self, day: DayCache) -> None:
        if day.total_ticks > 0 and len(day.snapshots) <= 1:
            raise CacheInvalidSnapshotError(
                "Invalid nautilus_native cache boundary snapshots: "
                f"date={day.key.date} cache_dir={self.cache_dir} snapshot_count={len(day.snapshots)} "
                "expected='more than one 5m_bar_close snapshot for a normal trading day'"
            )
        timestamps = [snap.timestamp_ms for snap in day.snapshots]
        if timestamps != sorted(timestamps):
            raise CacheInvalidSnapshotError(
                "Invalid nautilus_native cache snapshot order: "
                f"date={day.key.date} cache_dir={self.cache_dir}"
            )

    def load_range_strict(self, keys: list[CacheKey]) -> list[DayCache]:
        """Preflight full requested coverage, then return validated days.

        Detects both absent and stale files up front so the error message is
        accurate before any day is loaded.
        """
        missing: list[str] = []
        stale: list[str] = []

        for key in keys:
            exact_path = self._path_for(key)
            if exact_path.exists():
                # File with the exact name exists — still check for staleness
                # (key fields embedded in the name match, but schema/source may not).
                # Reuse the stored key from raw data to catch cross-field drift.
                try:
                    data = self._read_raw(exact_path)
                    stored_key = self._raw_key(data, key)
                    if self._stale_fields(key, stored_key):
                        stale.append(key.date)
                except Exception:
                    # Unreadable artifact — treat as missing.
                    missing.append(key.date)
            else:
                candidates = self._candidate_paths_for_date(key)
                if candidates:
                    # A file for this date exists but under a different key — stale.
                    stale.append(key.date)
                else:
                    missing.append(key.date)

        if missing:
            raise CacheMissError(
                "Missing nautilus_native cache day(s): "
                f"cache_dir={self.cache_dir} missing_dates={missing} "
                f"requested_dates={[key.date for key in keys]}"
            )
        if stale:
            raise CacheStaleError(
                "Stale nautilus_native cache day(s) detected in preflight: "
                f"cache_dir={self.cache_dir} stale_dates={stale} "
                f"requested_dates={[key.date for key in keys]} "
                "Rebuild the cache for these dates before evaluation."
            )
        return [self.load_strict(key) for key in keys]

    def list_available(self) -> list[str]:
        """List cached dates sorted chronologically."""
        files = sorted(self.cache_dir.glob("*.pkl.gz"))
        return sorted({f.name.split("__", 1)[0].replace(".pkl.gz", "") for f in files})

    def check_integrity(self, current_code_hash: str) -> tuple[list[str], list[str]]:
        """Return (valid_dates, stale_dates) based on code hash comparison."""
        valid: list[str] = []
        stale: list[str] = []
        for path in sorted(self.cache_dir.glob("*.pkl.gz")):
            if "__" not in path.name:
                continue
            try:
                data = self._read_raw(path)
                raw_key = self._raw_key(data, CacheKey("", "BTCUSDT", "", "", "compat_fixed_slippage"))
            except Exception:
                continue
            (valid if raw_key.code_hash == current_code_hash else stale).append(raw_key.date)
        return sorted(valid), sorted(stale)


class CacheReader:
    """Replays cached indicator snapshots for strategy evaluation."""

    def __init__(self, storage: CacheStorage):
        self.storage = storage

    def load_range(self, keys: list[CacheKey]) -> list[DayCache]:
        """Load multiple day caches in order, skipping missing cache for legacy callers."""
        days: list[DayCache] = []
        for key in keys:
            day = self.storage.load(key)
            if day is None:
                _log.warning("Cache miss for %s, skipping", key.date)
                continue
            days.append(day)
        return days

    def feed_to_registry(self, day: DayCache, registry: Any, strategy: Any) -> int:
        """Replay one day's snapshots into the registry and evaluate strategy."""
        signals_before = len(strategy.signals)

        for snap in day.snapshots:
            for key, value in snap.values.items():
                if value is not None:
                    registry.set(key, value)

            ts_s = snap.timestamp_ms / 1000.0
            try:
                strategy._evaluate(ts_s)
            except Exception:
                _log.warning(
                    "Strategy evaluation failed at ts_s=%.3f during cache replay",
                    ts_s,
                    exc_info=True,
                )

        if hasattr(strategy, "_sim") and strategy._sim is not None:
            try:
                strategy.on_stop()
            except Exception:
                pass

        return len(strategy.signals) - signals_before


def dates_missing_in_cache(
    *,
    storage: CacheStorage,
    dates: list[str],
    symbol: str,
    code_hash: str,
    actor_plan_hash: str,
    execution_mode: str,
) -> list[str]:
    """Return missing dates for idempotent incremental cache builds."""
    missing: list[str] = []
    for date in dates:
        key = CacheKey(
            date=date,
            symbol=symbol,
            code_hash=code_hash,
            actor_plan_hash=actor_plan_hash,
            execution_mode=execution_mode,
        )
        if not storage.exists(key):
            missing.append(date)
    return missing


# ── B3 PR1: Pre-flight Cache Coverage Check ──────────────────────────────────

@dataclass(frozen=True)
class CacheCoverageReport:
    """Result of a coverage pre-flight check for the Generator dispatch gate."""

    uncovered_dates: list[str]
    build_command: str
    resolved_context: CacheContext


def check_nautilus_cache_coverage(
    date_from: str,
    date_to: str,
    *,
    symbol: str = "btcusdt",
    cache_dir: Path = CACHE_DIR_DEFAULT,
) -> CacheCoverageReport:
    """Pre-flight: verify Nautilus-native cache covers every day in [date_from, date_to].

    Stale keys (wrong code_hash, actor_plan_hash, execution_mode) count as uncovered.
    Returns a CacheCoverageReport with the list of uncovered dates and the exact
    ``build_cache_nautilus.py`` command the operator must run to fill the gap.
    """
    context = resolve_nautilus_cache_context(
        symbol=symbol,
        execution_mode="compat_fixed_slippage",
    )
    storage = CacheStorage(cache_dir)

    # Collect all dates in the range
    try:
        from datetime import date, timedelta
        start = date.fromisoformat(date_from)
        end = date.fromisoformat(date_to)
    except (ValueError, TypeError):
        raise CacheContractError(
            f"Invalid date range: date_from={date_from} date_to={date_to}"
        )

    all_dates: list[str] = []
    current = start
    while current <= end:
        all_dates.append(current.isoformat())
        current += timedelta(days=1)

    # Check each date — use load() which returns None for missing AND stale.
    uncovered: list[str] = []
    for d in all_dates:
        key = CacheKey(
            date=d,
            symbol=context.symbol,
            code_hash=context.code_hash,
            actor_plan_hash=context.actor_plan_hash,
            execution_mode=context.execution_mode,
        )
        day = storage.load(key)
        if day is None:
            uncovered.append(d)

    # Build the exact CLI command for the missing range
    if uncovered:
        first_missing = uncovered[0]
        last_missing = uncovered[-1]
        cmd = (
            f"python scripts/build_cache_nautilus.py "
            f"--from {first_missing} --to {last_missing}"
        )
    else:
        cmd = f"python scripts/build_cache_nautilus.py --from {date_from} --to {date_to}"

    return CacheCoverageReport(
        uncovered_dates=uncovered,
        build_command=cmd,
        resolved_context=context,
    )
