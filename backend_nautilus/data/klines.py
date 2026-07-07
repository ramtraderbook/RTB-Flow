"""Generic klines aggregation helper from 1m parquet files.

Provides aggregate_klines(data_dir, replay_start_ms, interval_ms) plus
convenience wrappers aggregate_klines_1h and aggregate_klines_5m.

Design invariants:
- I-8: only buckets whose close_ms <= replay_start_ms are included
  (i.e. (bucket_idx + 1) * interval_ms <= replay_start_ms).
- Aggregation key: open_time // interval_ms.
- OHLCV: open=first, high=max, low=min, close=last, volume=sum.
- taker_buy_volume: sum if column present, else 0.0.
- timestamp: bucket_key * interval_ms (UTC open of the bucket).
- Output sorted ascending by timestamp.
- klines_1d.py is intentionally left untouched (zero-edit promise from Lote 4a).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd


# ── Process-local shared klines 1m DataFrame cache ─────────────────────────
# Key: (str(data_dir), symbol, replay_start_ms, bounds_key)
#   bounds_key = None for full-history; frozenset(max_bars_by_tf.items()) for bounded.
# Designed for the Nautilus replay path where multiple actors need the same
# raw 1m klines DataFrame during warmup seeding.  Cleared between runs.
_klines_cache: dict[tuple, pd.DataFrame] = {}

_TF_SECONDS: dict[str, int] = {
    "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400,
}


def load_klines_1m_df(
    data_dir: str | Path,
    replay_start_ms: int,
    symbol: str = "btcusdt",
    *,
    max_bars_by_tf: dict[str, int] | None = None,
    force_full: bool = False,
) -> pd.DataFrame | None:
    """Load raw 1m klines parquet files into a sorted DataFrame, cached per-run.

    Returns a DataFrame with an 'open_time' (int64) column plus OHLCV columns,
    sorted ascending by open_time, with only rows whose open_time < replay_start_ms.

    Cached by (str(data_dir), symbol, replay_start_ms). Subsequent calls within
    the same run return the identical DataFrame object.

    Args:
        data_dir: Root data directory (e.g. .../RTB-Flow-v1.0/data).
        replay_start_ms: Replay start timestamp in milliseconds.
            Rows with open_time >= replay_start_ms are excluded.
        symbol: Lowercase symbol name.
        max_bars_by_tf: Reserved for Phase 3 bounded warmup (not yet active).
            Always loads full history when this is None or force_full=True.
        force_full: If True, ignore max_bars_by_tf and load all files.

    Returns:
        Sorted DataFrame, or None if no klines_1m directory exists or no parquet files found.
    """
    # Normalize bounds for cache key — prevents bounded callers from
    # underfilling the cache for later full-history callers (and vice versa).
    if force_full or max_bars_by_tf is None:
        bounds_key = None  # full-history cache bucket
    else:
        bounds_key = frozenset(max_bars_by_tf.items())

    cache_key = (str(data_dir), symbol.lower(), replay_start_ms, bounds_key)
    if cache_key in _klines_cache:
        return _klines_cache[cache_key]

    klines_dir = Path(data_dir) / symbol.lower() / "klines_1m"
    if not klines_dir.is_dir():
        return None

    parquet_files = sorted(klines_dir.glob("*.parquet"))
    if not parquet_files:
        return None

    # Phase 3: bounded file selection.
    # When max_bars_by_tf is known, only load parquet files from the lookback
    # window needed to satisfy the warmup.  Falls back to full history when
    # the date cannot be determined (non-parseable filenames) or when
    # force_full=True.
    if max_bars_by_tf and not force_full:
        max_days = 0
        for tf, bars in max_bars_by_tf.items():
            tf_s = _TF_SECONDS.get(tf, 86400)
            days = (bars * tf_s) / 86_400.0
            if days > max_days:
                max_days = days
        lookback_days = int(max_days) + 2  # +2 extra days for UTC boundary safety

        replay_date = datetime.fromtimestamp(replay_start_ms / 1000, tz=timezone.utc)
        start_date = replay_date - timedelta(days=lookback_days)

        dated: list[tuple[datetime, Path]] = []
        for fpath in parquet_files:
            try:
                d = datetime.strptime(fpath.stem, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                dated.append((d, fpath))
            except ValueError:
                dated = []
                break
        if dated:
            parquet_files = [fp for d, fp in dated if start_date <= d <= replay_date]

    frames = []
    for fpath in parquet_files:
        try:
            df = pd.read_parquet(fpath)
            frames.append(df)
        except Exception:
            continue

    if not frames:
        return None

    all_df = pd.concat(frames, ignore_index=True)

    if "open_time" not in all_df.columns:
        return None

    all_df["open_time"] = all_df["open_time"].astype("int64")
    all_df = all_df[all_df["open_time"] < replay_start_ms]
    all_df = all_df.sort_values("open_time", kind="mergesort").reset_index(drop=True)

    _klines_cache[cache_key] = all_df
    return all_df


def clear_klines_cache() -> None:
    """Empty the process-local shared klines cache."""
    _klines_cache.clear()


def aggregate_klines(
    data_dir: str | Path,
    replay_start_ms: int,
    interval_ms: int,
    symbol: str = "btcusdt",
    max_bars: int | None = None,
) -> list[dict]:
    """Aggregate 1m klines into OHLCV bars of arbitrary interval.

    Reuses the shared `_klines_cache` via `load_klines_1m_df(force_full=True)`.
    Bucket-based I-8 filtering, OHLCV aggregation, and `max_bars` truncation are
    applied on a copy of the cached DataFrame — the cache itself is never mutated.

    Args:
        data_dir: Root data directory (e.g. .../RTB-Flow-v1.0/data).
        replay_start_ms: Replay start timestamp in milliseconds.
            Only buckets whose close_ms <= replay_start_ms are included (I-8).
        interval_ms: Bucket duration in milliseconds (e.g. 3_600_000 for 1h).
        symbol: Lowercase symbol name for directory lookup.

    Returns:
        List of dicts sorted ascending by timestamp, each with keys:
            'open', 'high', 'low', 'close', 'volume', 'taker_buy_volume', 'timestamp'.
        Empty list if data_dir does not exist or no parquet files found.

    Invariant I-8: included iff (bucket_key + 1) * interval_ms <= replay_start_ms
        i.e. the full bucket has closed before replay begins.
    """
    all_df = load_klines_1m_df(data_dir, replay_start_ms, symbol=symbol, force_full=True)
    if all_df is None:
        return []

    bucket_key = all_df["open_time"] // interval_ms
    max_bucket_key = (replay_start_ms // interval_ms) - 1
    mask = bucket_key <= max_bucket_key

    if not mask.any():
        return []

    filtered = all_df.loc[mask].copy()
    filtered["bucket_key"] = filtered["open_time"] // interval_ms
    filtered = filtered.sort_values("open_time", kind="mergesort")

    agg_dict: dict[str, tuple] = {
        "open": ("open", "first"),
        "high": ("high", "max"),
        "low": ("low", "min"),
        "close": ("close", "last"),
        "volume": ("volume", "sum"),
    }
    has_taker_buy = "taker_buy_volume" in filtered.columns
    if has_taker_buy:
        agg_dict["taker_buy_volume"] = ("taker_buy_volume", "sum")

    grouped = filtered.groupby("bucket_key", sort=True).agg(**agg_dict)
    grouped = grouped.reset_index()
    grouped["timestamp"] = grouped["bucket_key"].astype("int64") * interval_ms

    if not has_taker_buy:
        grouped["taker_buy_volume"] = 0.0

    grouped["open"] = grouped["open"].astype(float)
    grouped["high"] = grouped["high"].astype(float)
    grouped["low"] = grouped["low"].astype(float)
    grouped["close"] = grouped["close"].astype(float)
    grouped["volume"] = grouped["volume"].astype(float)
    grouped["taker_buy_volume"] = grouped["taker_buy_volume"].astype(float)
    grouped["timestamp"] = grouped["timestamp"].astype(int)

    result: list[dict] = grouped[
        ["open", "high", "low", "close", "volume", "taker_buy_volume", "timestamp"]
    ].to_dict("records")

    if max_bars is not None and max_bars > 0:
        return result[-max_bars:]
    return result


def aggregate_klines_1h(
    data_dir: str | Path,
    replay_start_ms: int,
    symbol: str = "btcusdt",
    max_bars: int | None = 720,
) -> list[dict]:
    """Aggregate 1m parquet files into 1h OHLCV bars (I-8 compliant)."""
    return aggregate_klines(data_dir, replay_start_ms, 3_600_000, symbol=symbol, max_bars=max_bars)


def aggregate_klines_5m(
    data_dir: str | Path,
    replay_start_ms: int,
    symbol: str = "btcusdt",
    max_bars: int | None = 48,
) -> list[dict]:
    """Aggregate 1m parquet files into 5m OHLCV bars (I-8 compliant)."""
    return aggregate_klines(data_dir, replay_start_ms, 300_000, symbol=symbol, max_bars=max_bars)
