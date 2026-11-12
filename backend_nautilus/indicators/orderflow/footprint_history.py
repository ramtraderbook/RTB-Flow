"""Naked footprint-VPOC history reconstructed from CLOSED 1m klines (issue #270 audit).

FootprintActor's NakedVPOCTracker used to start empty at every replay chunk
(live keeps it in the running process), so saved cache days lacked naked VPOCs
formed before the chunk start — the 1D list (50 naked) spans far more than the
60-day warmup.

This replays, bar by bar per timeframe over the WHOLE available history, the
tracker's own order of operations using its own methods: 1m candles of a bar
(each candle's own [low, high]; gaps between candles are not touches) mark
earlier VPOCs visited, then the closing bar's VPOC is added (dedup, caps,
visited retention) and ``bars_ago`` is incremented. Each bar's VPOC uses the
SAME binning as ``FootprintCalculator.seed_live_bar_from_klines`` (kline volume
spread evenly over the $10 bins between low and high; lowest price wins ties,
like ``_build_profile``). It is an approximation at 1-minute resolution.
A candle counts only if fully closed at the reference (open_time + 60s <= ref).
"""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd

from backend_nautilus.indicators.general.volume_profile_history import _touched_mask, closed_minutes

_MIN_COMPLETENESS = 0.95


def _bar_vpocs(closed: pd.DataFrame, period_ms: int, tick: float) -> pd.DataFrame:
    d = closed[(closed["volume"] > 0) & (closed["low"] > 0) & (closed["high"] >= closed["low"])]
    low_bin = np.floor(d["low"].to_numpy() / tick) * tick
    high_bin = np.floor(d["high"].to_numpy() / tick) * tick
    n = np.rint((high_bin - low_bin) / tick).astype(np.int64) + 1
    period = (d["open_time"].to_numpy() // period_ms) * period_ms
    offsets = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    bins = pd.DataFrame({
        "period": np.repeat(period, n),
        "bin": np.repeat(low_bin, n) + offsets * tick,
        "vol": np.repeat(d["volume"].to_numpy() / n, n),
    })
    by_bin = bins.groupby(["period", "bin"], sort=True)["vol"].sum().reset_index()
    by_bin = by_bin.sort_values(["period", "vol", "bin"], ascending=[True, False, True], kind="mergesort")
    vpoc = by_bin.drop_duplicates("period", keep="first").set_index("period")
    all_period = (closed["open_time"] // period_ms) * period_ms
    table = closed.assign(period=all_period).groupby("period", sort=True).agg(minutes=("open_time", "size"))
    table["vpoc"] = vpoc["bin"]
    table["vpoc_vol"] = vpoc["vol"]
    return table


def seed_footprint_naked(tracker, df: pd.DataFrame | None, ref_ms: int, *, timeframes: dict[str, int], tick: float) -> dict[str, int]:
    """Mutates ``tracker`` with the naked history at ``ref_ms``; returns naked counts per TF."""
    counts = {tf: 0 for tf in timeframes}
    if df is None or df.empty or ref_ms <= 0:
        return counts
    closed = closed_minutes(df, ref_ms)
    if closed.empty:
        return counts
    times = closed["open_time"].to_numpy()
    lows = closed["low"].to_numpy(dtype=float)
    highs = closed["high"].to_numpy(dtype=float)
    for tf, secs in timeframes.items():
        period_ms = int(secs) * 1000
        current_start = (ref_ms // period_ms) * period_ms
        table = _bar_vpocs(closed, period_ms, tick)
        tol = tracker._get_tolerance(tf)
        expected = period_ms // 60_000
        starts = table.index.to_numpy(dtype=np.int64)
        bounds = np.searchsorted(times, np.concatenate([starts, starts + period_ms]))
        i0s, i1s = bounds[: len(starts)], bounds[len(starts):]
        minutes = table["minutes"].to_numpy()
        vpocs = table["vpoc"].to_numpy(dtype=float)
        vvols = table["vpoc_vol"].to_numpy(dtype=float)
        for k, start in enumerate(starts):
            start = int(start)
            close_dt = None
            live = [v for v in tracker._vpocs.get(tf, []) if not v["visited"]]
            if live:
                prices = np.array([v["price"] for v in live], dtype=float)
                hit = _touched_mask(prices, np.full(prices.size, tol), lows[i0s[k]:i1s[k]], highs[i0s[k]:i1s[k]])
                if hit.any():
                    close_dt = datetime.fromtimestamp((start + period_ms) / 1000.0, tz=timezone.utc)
                    for v, h in zip(live, hit):
                        if h:
                            v["visited"] = True
                            v["visited_at"] = close_dt
            if start >= current_start:
                continue  # current bar: touches only
            if not np.isfinite(vpocs[k]) or vpocs[k] <= 0:
                continue  # live close_period neither adds nor increments without a VPOC
            if minutes[k] >= _MIN_COMPLETENESS * expected:
                close_dt = close_dt or datetime.fromtimestamp((start + period_ms) / 1000.0, tz=timezone.utc)
                tracker.add_vpoc(timeframe=tf, vpoc_price=float(vpocs[k]), vpoc_volume=float(vvols[k]),
                                 bar_close_time=close_dt)
            # A traded bar always advances bars_ago (as in live), even when its
            # 1m data is too incomplete to trust its VPOC.
            tracker.increment_bars(tf)
        counts[tf] = sum(1 for v in tracker._vpocs.get(tf, []) if not v["visited"])
    return counts
