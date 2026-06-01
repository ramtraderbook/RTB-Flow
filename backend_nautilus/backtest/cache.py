"""Indicator Stream Cache for Nautilus backtester.

Captures registry snapshots at bar intervals during tick replay,
saves them as compressed day files, and replays them for fast
strategy evaluation without re-running actors.

Architecture:
  1. CacheWriter: Captures registry snapshots at 5m bar closes during replay.
  2. CacheStorage: Saves/loads day files (YYYY-MM-DD.pkl.gz).
  3. CacheReader: Loads day files, yields bar events for strategy evaluation.

Cache invalidation: Snapshots include a code_hash (MD5 of indicator source files)
so the cache warns if indicator code has changed since build time.
"""
from __future__ import annotations

import gzip
import hashlib
import logging
import os
import pickle
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)


CACHE_DIR_DEFAULT = Path("data/indicator_cache/btcusdt_precise")


def _code_hash(indicator_dirs: list[Path]) -> str:
    """Compute a stable hash of indicator source code for cache invalidation."""
    hasher = hashlib.md5()
    for d in indicator_dirs:
        if not d.exists():
            continue
        for py_file in sorted(d.rglob("*.py")):
            hasher.update(py_file.read_bytes())
    return hasher.hexdigest()[:16]


def _compute_hash_for_backend_nautilus() -> str:
    """Compute code hash from all Nautilus indicator actors."""
    from pathlib import Path
    project_root = Path(__file__).resolve().parent.parent.parent
    return _code_hash([
        project_root / "backend_nautilus" / "indicators" / "general",
        project_root / "backend_nautilus" / "indicators" / "orderflow",
        project_root / "backend_nautilus" / "indicators" / "technical",
    ])


@dataclass
class CacheKey:
    """Unique cache key for one day and execution context."""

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
    """Point-in-time snapshot of indicator values at a bar close."""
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


class CacheWriter:
    """Captures registry snapshots during a live backtest replay."""

    def __init__(self, registry: Any):
        self._registry = registry
        self._snapshots: list[RegistrySnapshot] = []

    def snapshot(self, timestamp_ms: int) -> None:
        """Capture ALL indicator values from the registry at this timestamp."""
        values = {}
        # Extract all known keys from the registry adapter
        if hasattr(self._registry, '_values'):
            values = dict(self._registry._values)
        elif hasattr(self._registry, 'get_all'):
            values = self._registry.get_all()
        else:
            # Fallback: try to copy known keys
            try:
                values = {k: self._registry.get(k) for k in dir(self._registry) if not k.startswith('_')}
            except Exception:
                pass

        self._snapshots.append(RegistrySnapshot(
            timestamp_ms=timestamp_ms,
            values=values,
            metadata={"snapshot_time_ms": timestamp_ms},
        ))

    @property
    def snapshots(self) -> list[RegistrySnapshot]:
        return self._snapshots

    def clear(self) -> None:
        self._snapshots.clear()


class CacheStorage:
    """File-based storage for indicator cache files."""

    def __init__(self, cache_dir: Path = CACHE_DIR_DEFAULT):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _legacy_path_for(self, date: str) -> Path:
        return self.cache_dir / f"{date}.pkl.gz"

    def _path_for(self, key: CacheKey) -> Path:
        return self.cache_dir / key.file_name()

    def exists(self, key: CacheKey) -> bool:
        return self._path_for(key).exists() or self._legacy_path_for(key.date).exists()

    def save(self, day_cache: DayCache) -> None:
        """Save a day's cache to disk."""
        data = {
            "key": {
                "date": day_cache.key.date,
                "symbol": day_cache.key.symbol,
                "code_hash": day_cache.key.code_hash,
                "actor_plan_hash": day_cache.key.actor_plan_hash,
                "execution_mode": day_cache.key.execution_mode,
            },
            "snapshots": [(s.timestamp_ms, s.values, s.metadata) for s in day_cache.snapshots],
            "total_ticks": day_cache.total_ticks,
            "timeframes": day_cache.timeframes,
        }
        path = self._path_for(day_cache.key)
        with gzip.open(str(path), "wb") as f:
            pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)

    def save_empty(self, key: CacheKey) -> None:
        self.save(DayCache(key=key, snapshots=[], total_ticks=0))

    def _warn_stale(self, requested: CacheKey, found: CacheKey) -> None:
        _log.warning(
            "Stale cache rejected for %s (%s). requested=[%s,%s,%s,%s] found=[%s,%s,%s,%s]",
            requested.date,
            requested.symbol,
            requested.code_hash,
            requested.actor_plan_hash,
            requested.execution_mode,
            requested.symbol,
            found.code_hash,
            found.actor_plan_hash,
            found.execution_mode,
            found.symbol,
        )

    def load(self, key: CacheKey) -> DayCache | None:
        """Load a day's cache from disk."""
        path = self._path_for(key)
        if not path.exists():
            # Date exists but with a different key schema/hash -> stale candidate.
            date_prefix = f"{key.date}__{key.symbol.upper()}__"
            candidates = sorted(self.cache_dir.glob(f"{date_prefix}*.pkl.gz"))
            if candidates:
                with gzip.open(str(candidates[0]), "rb") as f:
                    data = pickle.load(f)
                raw_key = data.get("key") or {
                    "date": data.get("date", key.date),
                    "symbol": key.symbol,
                    "code_hash": data.get("code_hash", ""),
                    "actor_plan_hash": data.get("actor_plan_hash", ""),
                    "execution_mode": key.execution_mode,
                }
                self._warn_stale(key, CacheKey(**raw_key))
                return None

            legacy_path = self._legacy_path_for(key.date)
            if not legacy_path.exists():
                return None
            path = legacy_path

        with gzip.open(str(path), "rb") as f:
            data = pickle.load(f)

        raw_key = data.get("key") or {
            "date": data.get("date", key.date),
            "symbol": key.symbol,
            "code_hash": data.get("code_hash", ""),
            "actor_plan_hash": data.get("actor_plan_hash", ""),
            "execution_mode": key.execution_mode,
        }
        stored_key = CacheKey(**raw_key)

        if (
            stored_key.code_hash != key.code_hash
            or stored_key.actor_plan_hash != key.actor_plan_hash
            or stored_key.execution_mode != key.execution_mode
            or stored_key.symbol.upper() != key.symbol.upper()
        ):
            self._warn_stale(key, stored_key)
            return None

        snapshots = [RegistrySnapshot(ts, vals, meta) for ts, vals, meta in data["snapshots"]]
        return DayCache(
            key=stored_key,
            snapshots=snapshots,
            total_ticks=data["total_ticks"],
            timeframes=data.get("timeframes", ["5m", "15m", "1h", "4h", "1D"]),
        )

    def list_available(self) -> list[str]:
        """List cached dates sorted chronologically."""
        files = sorted(self.cache_dir.glob("*.pkl.gz"))
        return sorted({f.name.split("__", 1)[0] for f in files})

    def check_integrity(self, current_code_hash: str) -> tuple[list[str], list[str]]:
        """Return (valid_dates, stale_dates) based on code hash comparison."""
        valid = []
        stale = []
        for date in self.list_available():
            legacy_key = CacheKey(date=date, symbol="BTCUSDT", code_hash=current_code_hash, actor_plan_hash="", execution_mode="compat_fixed_slippage")
            day = self.load(legacy_key)
            if day is None:
                continue
            valid.append(date)
        return valid, stale


class CacheReader:
    """Replays cached indicator snapshots for strategy evaluation."""

    def __init__(self, storage: CacheStorage):
        self.storage = storage

    def load_range(self, keys: list[CacheKey]) -> list[DayCache]:
        """Load multiple day caches in order."""
        days = []
        for key in keys:
            day = self.storage.load(key)
            if day is None:
                _log.warning(f"Cache miss for {key.date}, skipping")
                continue
            days.append(day)
        return days

    def feed_to_registry(self, day: DayCache, registry: Any, strategy: Any) -> int:
        """Replay one day's snapshots into the registry and evaluate strategy.

        Returns the number of signals generated.
        """
        signals_before = len(strategy.signals)

        for snap in day.snapshots:
            # Update registry with snapshot values
            for key, value in snap.values.items():
                if value is not None:
                    registry.set(key, value)

            # Evaluate strategy at this bar close
            ts_s = snap.timestamp_ms / 1000.0
            try:
                strategy._evaluate(ts_s)
            except Exception:
                pass

        # Process exits for the day
        if hasattr(strategy, '_sim') and strategy._sim is not None:
            _ = day.snapshots[-1].timestamp_ms if day.snapshots else 0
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
