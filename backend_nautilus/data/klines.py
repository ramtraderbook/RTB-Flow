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


def aggregate_klines(
    data_dir: str | Path,
    replay_start_ms: int,
    interval_ms: int,
    symbol: str = "btcusdt",
    max_bars: int | None = None,
) -> list[dict]:
    """Aggregate 1m klines parquet files into OHLCV bars of arbitrary interval.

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
    klines_dir = Path(data_dir) / symbol.lower() / "klines_1m"
    if not klines_dir.is_dir():
        return []

    parquet_files = sorted(klines_dir.glob("*.parquet"))
    if max_bars is not None and max_bars > 0:
        # Actor seed paths only consume the trailing N closed bars. Avoid reading
        # the entire 1m history for every Nautilus run; include one extra day so
        # the first/last aggregated buckets remain complete at UTC boundaries.
        dated = []
        for fpath in parquet_files:
            try:
                dated.append((datetime.strptime(fpath.stem, "%Y-%m-%d").replace(tzinfo=timezone.utc), fpath))
            except ValueError:
                dated = []
                break
        if dated:
            replay_day = datetime.fromtimestamp(replay_start_ms / 1000, tz=timezone.utc)
            latest_day = min(replay_day, max(day for day, _ in dated))
            lookback_days = (max_bars * interval_ms) // 86_400_000 + 2
            start_day = latest_day - timedelta(days=lookback_days)
            parquet_files = [
                fpath for day, fpath in dated
                if start_day <= day <= latest_day
            ]
    if not parquet_files:
        return []

    frames = []
    for fpath in parquet_files:
        try:
            df = pd.read_parquet(fpath)
            frames.append(df)
        except Exception:
            continue

    if not frames:
        return []

    all_df = pd.concat(frames, ignore_index=True)

    if "open_time" not in all_df.columns:
        return []

    all_df["open_time"] = all_df["open_time"].astype("int64")

    # Group by bucket
    all_df["bucket_key"] = all_df["open_time"] // interval_ms

    # Apply I-8 filter: only include buckets fully closed before replay_start_ms
    # bucket_close_ms = (bucket_key + 1) * interval_ms
    # Included iff bucket_close_ms <= replay_start_ms
    # => bucket_key + 1 <= replay_start_ms // interval_ms
    # => bucket_key <= (replay_start_ms // interval_ms) - 1
    max_bucket_key = (replay_start_ms // interval_ms) - 1
    filtered = all_df[all_df["bucket_key"] <= max_bucket_key]

    if filtered.empty:
        return []

    has_taker_buy = "taker_buy_volume" in filtered.columns

    result: list[dict] = []
    for bucket_key, group in filtered.groupby("bucket_key", sort=True):
        group_sorted = group.sort_values("open_time")
        open_price = float(group_sorted["open"].iloc[0])
        high_price = float(group_sorted["high"].max())
        low_price = float(group_sorted["low"].min())
        close_price = float(group_sorted["close"].iloc[-1])
        volume = float(group_sorted["volume"].sum())
        taker_buy = float(group_sorted["taker_buy_volume"].sum()) if has_taker_buy else 0.0
        timestamp = int(bucket_key) * interval_ms

        result.append({
            "open": open_price,
            "high": high_price,
            "low": low_price,
            "close": close_price,
            "volume": volume,
            "taker_buy_volume": taker_buy,
            "timestamp": timestamp,
        })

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
