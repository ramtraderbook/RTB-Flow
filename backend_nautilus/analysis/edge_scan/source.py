"""Read-only cache loading and forward-price fallback for edge scan."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from backend_nautilus.analysis.edge_scan.models import Bar

BAR_MS = 300_000


class CacheCoverageError(RuntimeError):
    """Raised when a requested window has dates without valid cache coverage."""

    def __init__(self, message: str, *, code_hash: str, uncovered_dates: list[str]):
        super().__init__(message)
        self.code_hash = code_hash
        self.uncovered_dates = list(uncovered_dates)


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
    from backend_nautilus.backtest.cache import (
        CacheKey,
        CacheStorage,
        is_dead_day,
    )

    storage = CacheStorage(cache_path)
    covered: list[str] = []
    uncovered: list[str] = []
    for d in dates:
        key = CacheKey.from_context(context, date=d)
        day = storage.load(key)
        if day is None or is_dead_day(day.snapshots):
            uncovered.append(d)
        else:
            covered.append(d)
    return WindowCoverage(
        dates=tuple(dates), covered=tuple(covered), uncovered=tuple(uncovered)
    )


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _extract_ohlc(values: dict[str, Any]) -> tuple[float | None, float | None, float | None]:
    close = _finite_float(values.get("ohlcv_5m_close"))
    high = _finite_float(values.get("ohlcv_5m_high"))
    low = _finite_float(values.get("ohlcv_5m_low"))
    current = values.get("ohlcv_5m_current")
    if isinstance(current, dict):
        if close is None:
            close = _finite_float(current.get("close"))
        if high is None:
            high = _finite_float(current.get("high"))
        if low is None:
            low = _finite_float(current.get("low"))
    return close, high, low


def load_bars_from_cache(
    context: Any,
    *,
    dates: list[str],
    cache_dir: str | Path,
) -> list[Bar]:
    """Load 5m snapshots for *dates* read-only through CacheStorage.load()."""
    if not dates:
        return []
    from backend_nautilus.backtest.cache import (
        CacheKey,
        CacheStorage,
        is_dead_day,
    )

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
        day = storage.load(key)
        if day is None or is_dead_day(day.snapshots):
            missing.append(d)
            continue
        for snap in sorted(day.snapshots, key=lambda s: s.timestamp_ms):
            vals = dict(snap.values or {})
            close, high, low = _extract_ohlc(vals)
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
        close = _finite_float(row["close"])
        high = _finite_float(row["high"])
        low = _finite_float(row["low"])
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
