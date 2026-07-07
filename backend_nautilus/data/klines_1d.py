"""aggregate_klines_1d — shared helper that aggregates klines_1m parquet files into 1D OHLCV.

Used by VWAPActor, PriceLevelsActor, VolumeProfileActor, and VwapMultiperiodActor seed paths.
Both the Actor seed path and the master-calc harness seed from this SAME output (R1).

Reuses the shared `_klines_cache` via `load_klines_1m_df(force_full=True)` from
`backend_nautilus.data.klines`.  The bucket-based I-8 filter, vectorized OHLCV
aggregation, and `max_days` truncation are applied on a copy of the cached
DataFrame — the cache itself is never mutated.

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

from pathlib import Path

import pandas as pd

from backend_nautilus.data.klines import load_klines_1m_df


def aggregate_klines_1d(
    data_dir: str | Path,
    replay_start_ms: int,
    symbol: str = "btcusdt",
    max_days: int | None = 365,
) -> list[dict]:
    """Aggregate 1m klines parquet files into daily OHLCV bars.

    Reuses the shared klines 1m cache so repeated calls from multiple actors
    (VWAPActor, PriceLevelsActor, VolumeProfileActor, VwapMultiperiodActor)
    are near-instant after the first cache miss.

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
    all_df = load_klines_1m_df(data_dir, replay_start_ms, symbol=symbol, force_full=True)
    if all_df is None:
        return []

    day_key = all_df["open_time"] // 86_400_000
    max_day_key = (replay_start_ms // 86_400_000) - 1
    mask = day_key <= max_day_key

    if not mask.any():
        return []

    filtered = all_df.loc[mask].copy()
    filtered["day_key"] = filtered["open_time"] // 86_400_000
    filtered = filtered.sort_values("open_time", kind="mergesort")

    has_taker_buy = "taker_buy_volume" in filtered.columns

    agg_dict: dict[str, tuple] = {
        "open": ("open", "first"),
        "high": ("high", "max"),
        "low": ("low", "min"),
        "close": ("close", "last"),
        "volume": ("volume", "sum"),
    }
    if has_taker_buy:
        agg_dict["taker_buy_volume"] = ("taker_buy_volume", "sum")

    grouped = filtered.groupby("day_key", sort=True).agg(**agg_dict)
    grouped = grouped.reset_index()
    grouped["timestamp"] = grouped["day_key"].astype("int64") * 86_400_000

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

    if max_days is not None and max_days > 0:
        return result[-max_days:]
    return result
