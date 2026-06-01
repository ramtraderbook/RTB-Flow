"""aggregate_klines_1d — shared helper that aggregates klines_1m parquet files into 1D OHLCV.

Used by VWAPActor, PriceLevelsActor, and FootprintActor seed paths.
Both the Actor seed path and the master-calc harness seed from this SAME output (R1).

Design invariants:
- I-8: only days whose close_ms <= replay_start_ms are included (strictly before replay).
- Aggregation key: open_time // 86_400_000 (UTC day boundary, same as klines_1D from Binance).
- OHLCV: open=first, high=max, low=min, close=last, volume=sum.
- taker_buy_volume: sum of 'taker_buy_volume' column if present.
- timestamp: UTC day open ms (day_key * 86_400_000).
- Output keys: 'open', 'high', 'low', 'close', 'volume', 'taker_buy_volume', 'timestamp'.
- Output is sorted ascending by timestamp.
- Only days strictly before replay_start_ms (day_close_ms = (day_key+1)*86_400_000 <= replay_start_ms).
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd


def aggregate_klines_1d(
    data_dir: str | Path,
    replay_start_ms: int,
    symbol: str = "btcusdt",
    max_days: int | None = 365,
) -> list[dict]:
    """Aggregate 1m klines parquet files into daily OHLCV bars.

    Args:
        data_dir: Root data directory (e.g. .../RTB-Flow-v1.0/data).
        replay_start_ms: Replay start timestamp in milliseconds (exclusive upper bound
            for closed days). Only days whose close_ms <= replay_start_ms are included.
        symbol: Lowercase symbol name for directory lookup.

    Returns:
        List of dicts sorted ascending by timestamp, each with keys:
            'open', 'high', 'low', 'close', 'volume', 'taker_buy_volume', 'timestamp'.
        Empty list if data_dir does not exist or no parquet files found.

    Invariant I-8: included iff (day_key + 1) * 86_400_000 <= replay_start_ms
        i.e., the full day has closed before replay begins.
    """
    klines_dir = Path(data_dir) / symbol.lower() / "klines_1m"
    if not klines_dir.is_dir():
        return []

    parquet_files = sorted(klines_dir.glob("*.parquet"))
    if max_days is not None and max_days > 0:
        # Seed consumers only use bounded trailing windows (up to 365 daily
        # klines). Do not scan the full 1m history on every Nautilus run.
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
            start_day = latest_day - timedelta(days=max_days + 1)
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

    # Normalize column names: open_time can be int or float
    if "open_time" not in all_df.columns:
        return []

    all_df["open_time"] = all_df["open_time"].astype("int64")

    # Group by UTC day
    all_df["day_key"] = all_df["open_time"] // 86_400_000

    # Apply I-8 filter: only include days fully closed before replay_start_ms
    # day_close_ms = (day_key + 1) * 86_400_000
    # Included iff day_close_ms <= replay_start_ms
    max_day_key = (replay_start_ms // 86_400_000) - 1
    filtered = all_df[all_df["day_key"] <= max_day_key]

    if filtered.empty:
        return []

    has_taker_buy = "taker_buy_volume" in filtered.columns

    # Aggregate per day
    result: list[dict] = []
    for day_key, group in filtered.groupby("day_key", sort=True):
        group_sorted = group.sort_values("open_time")
        open_price = float(group_sorted["open"].iloc[0])
        high_price = float(group_sorted["high"].max())
        low_price = float(group_sorted["low"].min())
        close_price = float(group_sorted["close"].iloc[-1])
        volume = float(group_sorted["volume"].sum())
        taker_buy = float(group_sorted["taker_buy_volume"].sum()) if has_taker_buy else 0.0
        timestamp = int(day_key) * 86_400_000

        result.append({
            "open": open_price,
            "high": high_price,
            "low": low_price,
            "close": close_price,
            "volume": volume,
            "taker_buy_volume": taker_buy,
            "timestamp": timestamp,
        })

    if max_days is not None and max_days > 0:
        return result[-max_days:]
    return result
