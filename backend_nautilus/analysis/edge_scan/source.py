"""Read-only cache loading and forward-price fallback for edge scan."""
from __future__ import annotations

import gc
import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from backend_nautilus.analysis.edge_scan.columns import (
    CompactBuilder,
    extract_ohlc,
    finite_float,
    merge_columnar,
)
from backend_nautilus.analysis.edge_scan.models import Bar, ColumnarBars

BAR_MS = 300_000


class CacheCoverageError(RuntimeError):
    """Raised when a requested window has dates without valid cache coverage."""

    def __init__(self, message: str, *, code_hash: str, uncovered_dates: list[str]):
        super().__init__(message)
        self.code_hash = code_hash
        self.uncovered_dates = list(uncovered_dates)


class CacheDayLoadError(RuntimeError):
    """A covered cache day failed to load for a non-coverage reason.

    The underlying exception type is preserved in the message (e.g.
    ``MemoryError while loading 2026-07-24``) so the CLI never mislabels an
    unloadable-but-covered day as "no cache coverage" or "corrupt".
    """

    def __init__(self, day: str, exc: BaseException):
        self.day = day
        self.exception_type = type(exc).__name__
        detail = str(exc)
        message = f"{self.exception_type} while loading {day}"
        if detail:
            message += f": {detail}"
        super().__init__(message)
        self.original = exc


@dataclass(frozen=True)
class WindowCoverage:
    dates: tuple[str, ...]
    covered: tuple[str, ...]
    uncovered: tuple[str, ...]

    @property
    def covered_count(self) -> int:
        return len(self.covered)

    @property
    def total_count(self) -> int:
        return len(self.dates)


def _iter_dates(date_from: str, date_to: str) -> list[str]:
    try:
        start = date.fromisoformat(date_from)
        end = date.fromisoformat(date_to)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid date range: {date_from}..{date_to}: {exc}") from exc
    if start > end:
        raise ValueError(f"date_from must be <= date_to: {date_from}..{date_to}")
    out: list[str] = []
    cur = start
    while cur <= end:
        out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _load_day_strict(storage: Any, key: Any) -> Any | None:
    """Load one day with the real exception visible.

    ``CacheStorage.load()`` swallows every exception and returns ``None``; that
    is how an OOM used to surface as "corrupt"/"no coverage". ``load_strict()``
    propagates the real exception. Missing/stale/dead days are legitimate
    coverage gaps; every other exception is a hard load error.
    """
    try:
        return storage.load_strict(key)
    except Exception as exc:
        from backend_nautilus.backtest.cache import (
            CacheDeadDayError,
            CacheMissError,
            CacheStaleError,
        )

        if isinstance(exc, (CacheMissError, CacheStaleError, CacheDeadDayError)):
            return None
        raise CacheDayLoadError(key.date, exc) from exc


def _coverage_message(
    *,
    code_hash: str,
    cache_dir: Path,
    design_from: str,
    design_to: str,
    design_cov: WindowCoverage,
    holdout_from: str,
    holdout_to: str,
    holdout_cov: WindowCoverage,
) -> str:
    uncovered = sorted(set(design_cov.uncovered) | set(holdout_cov.uncovered))
    return (
        "no cache coverage for requested window(s): "
        f"code_hash={code_hash} cache_dir={cache_dir} "
        f"design={design_from}..{design_to} "
        f"covered={design_cov.covered_count}/{design_cov.total_count} "
        f"holdout={holdout_from}..{holdout_to} "
        f"covered={holdout_cov.covered_count}/{holdout_cov.total_count} "
        f"uncovered_dates={uncovered}"
    )


def check_cache_coverage(
    context: Any,
    *,
    date_from: str,
    date_to: str,
    cache_dir: str | Path,
) -> WindowCoverage:
    """Check cache coverage read-only without creating the cache directory."""
    dates = _iter_dates(date_from, date_to)
    cache_path = Path(cache_dir)
    if not cache_path.is_dir():
        return WindowCoverage(
            dates=tuple(dates), covered=(), uncovered=tuple(dates)
        )
    from backend_nautilus.backtest.cache import CacheKey, CacheStorage

    storage = CacheStorage(cache_path)
    covered: list[str] = []
    uncovered: list[str] = []
    for d in dates:
        key = CacheKey.from_context(context, date=d)
        day = _load_day_strict(storage, key)
        if day is None:
            uncovered.append(d)
        else:
            covered.append(d)
            del day
    return WindowCoverage(
        dates=tuple(dates), covered=tuple(covered), uncovered=tuple(uncovered)
    )


def stream_compact_bars(
    context: Any,
    *,
    design_from: str,
    design_to: str,
    holdout_from: str,
    holdout_to: str,
    cache_dir: str | Path,
    safety_check: Any = lambda: None,
) -> tuple[ColumnarBars, WindowCoverage, WindowCoverage]:
    """Stream cache days into compact columns, one day at a time.

    Design days are loaded first and define candidate key kinds (containers and
    excluded families are dropped immediately). Holdout-only days are then
    loaded, keeping only keys that exist in the design columns. Raw
    ``DayCache`` snapshots are released after each day, so peak memory is
    bounded by the compact columns rather than all raw snapshots at once.
    """
    design_dates = _iter_dates(design_from, design_to)
    holdout_dates = _iter_dates(holdout_from, holdout_to)
    cache_path = Path(cache_dir)
    if not cache_path.is_dir():
        design_cov = WindowCoverage(
            dates=tuple(design_dates), covered=(), uncovered=tuple(design_dates)
        )
        holdout_cov = WindowCoverage(
            dates=tuple(holdout_dates), covered=(), uncovered=tuple(holdout_dates)
        )
        raise CacheCoverageError(
            _coverage_message(
                code_hash=str(context.code_hash),
                cache_dir=cache_path,
                design_from=design_from,
                design_to=design_to,
                design_cov=design_cov,
                holdout_from=holdout_from,
                holdout_to=holdout_to,
                holdout_cov=holdout_cov,
            ),
            code_hash=str(context.code_hash),
            uncovered_dates=sorted(set(design_cov.uncovered) | set(holdout_cov.uncovered)),
        )

    from backend_nautilus.backtest.cache import CacheKey, CacheStorage

    storage = CacheStorage(cache_path)
    design_builder = CompactBuilder(discover=True)
    design_covered: list[str] = []
    design_uncovered: list[str] = []
    for i, day in enumerate(design_dates):
        safety_check()
        key = CacheKey.from_context(context, date=day)
        day_cache = _load_day_strict(storage, key)
        if day_cache is None:
            design_uncovered.append(day)
            continue
        safety_check()
        design_builder.add_day(day, day_cache.snapshots, safety_check=safety_check)
        design_covered.append(day)
        del day_cache
        if (i + 1) % 20 == 0:
            gc.collect()
    design_columns = design_builder.finalize(safety_check=safety_check)
    design_builder = None

    category_maps = {
        key: {value: idx for idx, value in enumerate(categories)}
        for key, (_, categories) in design_columns.categorical.items()
    }
    holdout_builder = CompactBuilder(
        discover=False,
        known_kinds=design_columns.key_kinds,
        category_maps=category_maps,
        allow_new_categories=False,
    )
    design_covered_set = set(design_covered)
    design_uncovered_set = set(design_uncovered)
    holdout_covered: list[str] = [
        day for day in holdout_dates if day in design_covered_set
    ]
    holdout_uncovered: list[str] = [
        day for day in holdout_dates if day in design_uncovered_set
    ]
    holdout_only = [
        day
        for day in holdout_dates
        if day not in design_covered_set and day not in design_uncovered_set
    ]
    for i, day in enumerate(holdout_only):
        safety_check()
        key = CacheKey.from_context(context, date=day)
        day_cache = _load_day_strict(storage, key)
        if day_cache is None:
            holdout_uncovered.append(day)
            continue
        safety_check()
        holdout_builder.add_day(day, day_cache.snapshots, safety_check=safety_check)
        holdout_covered.append(day)
        del day_cache
        if (i + 1) % 20 == 0:
            gc.collect()
    holdout_columns = holdout_builder.finalize(safety_check=safety_check)
    holdout_builder = None

    design_cov = WindowCoverage(
        dates=tuple(design_dates),
        covered=tuple(design_covered),
        uncovered=tuple(design_uncovered),
    )
    holdout_cov = WindowCoverage(
        dates=tuple(holdout_dates),
        covered=tuple(sorted(holdout_covered)),
        uncovered=tuple(sorted(holdout_uncovered)),
    )
    if design_cov.uncovered or holdout_cov.uncovered:
        raise CacheCoverageError(
            _coverage_message(
                code_hash=str(context.code_hash),
                cache_dir=cache_path,
                design_from=design_from,
                design_to=design_to,
                design_cov=design_cov,
                holdout_from=holdout_from,
                holdout_to=holdout_to,
                holdout_cov=holdout_cov,
            ),
            code_hash=str(context.code_hash),
            uncovered_dates=sorted(
                set(design_cov.uncovered) | set(holdout_cov.uncovered)
            ),
        )

    columns = merge_columnar(design_columns, holdout_columns, safety_check=safety_check)
    return columns, design_cov, holdout_cov


def load_bars_from_cache(
    context: Any,
    *,
    dates: list[str],
    cache_dir: str | Path,
) -> list[Bar]:
    """Legacy in-memory list loader (kept for tests/API; CLI uses streaming)."""
    if not dates:
        return []
    from backend_nautilus.backtest.cache import CacheKey, CacheStorage

    cache_path = Path(cache_dir)
    if not cache_path.is_dir():
        raise CacheCoverageError(
            "no cache coverage: cache directory does not exist: "
            f"cache_dir={cache_path} code_hash={context.code_hash}",
            code_hash=str(context.code_hash),
            uncovered_dates=sorted(dates),
        )
    storage = CacheStorage(cache_path)
    bars: list[Bar] = []
    missing: list[str] = []
    for d in sorted(dates):
        key = CacheKey.from_context(context, date=d)
        day = _load_day_strict(storage, key)
        if day is None:
            missing.append(d)
            continue
        for snap in sorted(day.snapshots, key=lambda s: s.timestamp_ms):
            vals = dict(snap.values or {})
            close, high, low = extract_ohlc(vals)
            bars.append(
                Bar(
                    timestamp_ms=int(snap.timestamp_ms),
                    day=d,
                    close=close,
                    high=high,
                    low=low,
                    values=vals,
                )
            )
        del day
    if missing:
        raise CacheCoverageError(
            "no cache coverage: missing or invalid cache day(s): "
            f"uncovered={sorted(missing)} code_hash={context.code_hash}",
            code_hash=str(context.code_hash),
            uncovered_dates=sorted(missing),
        )
    bars.sort(key=lambda b: b.timestamp_ms)
    return bars


def _aggregate_klines_day_to_5m(parquet_path: Path) -> dict[int, tuple[float, float, float]]:
    """Return {5m_bar_close_ms: (close, high, low)} from one 1m parquet day."""
    import pandas as pd

    try:
        df = pd.read_parquet(parquet_path)
    except Exception:
        return {}
    if df is None or "open_time" not in df.columns:
        return {}
    required = {"high", "low", "close"}
    if not required.issubset(df.columns):
        return {}
    df = df.copy()
    df["open_time"] = df["open_time"].astype("int64")
    df = df.sort_values("open_time", kind="mergesort")
    df["bucket"] = df["open_time"] // BAR_MS
    grouped = df.groupby("bucket", sort=True).agg(
        close=("close", "last"),
        high=("high", "max"),
        low=("low", "min"),
    )
    out: dict[int, tuple[float, float, float]] = {}
    for bucket, row in grouped.iterrows():
        ts_close = (int(bucket) + 1) * BAR_MS
        close = finite_float(row["close"])
        high = finite_float(row["high"])
        low = finite_float(row["low"])
        if close is not None and high is not None and low is not None:
            out[ts_close] = (close, high, low)
    return out


def fill_missing_ohlc_from_klines(
    bars: list[Bar], data_dir: str | Path, symbol: str = "btcusdt"
) -> list[Bar]:
    """Fill missing bar close/high/low from resampled 1m klines.

    Never fabricates prices: a bar whose 5m bucket is absent stays None.
    """
    if not bars:
        return []
    needed_days = sorted(
        {
            bar.day
            for bar in bars
            if bar.close is None or bar.high is None or bar.low is None
        }
    )
    if not needed_days:
        return list(bars)
    klines_dir = Path(data_dir) / symbol.lower() / "klines_1m"
    ohlc_by_ts: dict[int, tuple[float, float, float]] = {}
    for day in needed_days:
        path = klines_dir / f"{day}.parquet"
        if path.is_file():
            ohlc_by_ts.update(_aggregate_klines_day_to_5m(path))
    out: list[Bar] = []
    for bar in bars:
        close, high, low = bar.close, bar.high, bar.low
        if (close is None or high is None or low is None) and bar.timestamp_ms in ohlc_by_ts:
            k_close, k_high, k_low = ohlc_by_ts[bar.timestamp_ms]
            if close is None:
                close = k_close
            if high is None:
                high = k_high
            if low is None:
                low = k_low
        if (close, high, low) != (bar.close, bar.high, bar.low):
            out.append(
                Bar(
                    timestamp_ms=bar.timestamp_ms,
                    day=bar.day,
                    close=close,
                    high=high,
                    low=low,
                    values=bar.values,
                )
            )
        else:
            out.append(bar)
    return out


def fill_missing_ohlc_from_klines_columns(
    columns: ColumnarBars, data_dir: str | Path, symbol: str = "btcusdt", *, safety_check=lambda: None
) -> ColumnarBars:
    """Columnar equivalent of the klines fallback; never fabricates prices."""
    if len(columns) == 0:
        return columns
    missing = (
        ~np.isfinite(columns.close)
        | ~np.isfinite(columns.high)
        | ~np.isfinite(columns.low)
    )
    if not bool(missing.any()):
        return columns
    klines_dir = Path(data_dir) / symbol.lower() / "klines_1m"
    for code, day in enumerate(columns.day_names):
        safety_check()
        day_missing = missing & (columns.day_codes == code)
        if not bool(day_missing.any()):
            continue
        path = klines_dir / f"{day}.parquet"
        if not path.is_file():
            continue
        ohlc_by_ts = _aggregate_klines_day_to_5m(path)
        if not ohlc_by_ts:
            continue
        for idx in np.flatnonzero(day_missing).tolist():
            entry = ohlc_by_ts.get(int(columns.timestamps[idx]))
            if entry is None:
                continue
            k_close, k_high, k_low = entry
            if not math.isfinite(float(columns.close[idx])):
                columns.close[idx] = k_close
            if not math.isfinite(float(columns.high[idx])):
                columns.high[idx] = k_high
            if not math.isfinite(float(columns.low[idx])):
                columns.low[idx] = k_low
    return columns
