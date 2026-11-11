"""Naked footprint-VPOC history reconstructed from CLOSED 1m klines (issue #270 audit).

FootprintActor's NakedVPOCTracker used to start empty at every replay chunk
(live restores it from the running process / DB), so saved cache days lacked
naked VPOCs formed before the chunk start — the 1D list (50 naked) spans far
more than the 60-day warmup.

This replays, bar by bar per timeframe, the tracker's own order of operations
using its own methods: touches during a bar mark earlier VPOCs visited, then the
closing bar's VPOC is added (dedup, caps, visited retention) and ``bars_ago`` is
incremented. Each bar's VPOC uses the SAME binning as
``FootprintCalculator.seed_live_bar_from_klines`` (kline volume spread evenly
over the $10 bins between low and high; lowest price wins ties, like
``_build_profile``). It is an approximation at 1-minute resolution.
"""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd

_DAY_MS = 86_400_000
# How far back each TF is reconstructed. Short TFs reach their naked cap within
# hours/days, so older history cannot change the published lists (5% / 3% bands).
LOOKBACK_DAYS: dict[str, int | None] = {"5m": 14, "15m": 45, "1h": 180, "4h": 730, "1D": None}
_MIN_COMPLETENESS = 0.95


def _bar_vpocs(sub: pd.DataFrame, period_ms: int, tick: float) -> pd.DataFrame:
    d = sub[(sub["volume"] > 0) & (sub["low"] > 0) & (sub["high"] >= sub["low"])]
    low_bin = np.floor(d["low"].to_numpy() / tick) * tick
    high_bin = np.floor(d["high"].to_numpy() / tick) * tick
    n = np.rint((high_bin - low_bin) / tick).astype(np.int64) + 1
    period = (d["open_time"].to_numpy() // period_ms) * period_ms
    rep_period = np.repeat(period, n)
    offsets = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    rep_bin = np.repeat(low_bin, n) + offsets * tick
    rep_vol = np.repeat(d["volume"].to_numpy() / n, n)
    bins = pd.DataFrame({"period": rep_period, "bin": rep_bin, "vol": rep_vol})
    by_bin = bins.groupby(["period", "bin"], sort=True)["vol"].sum().reset_index()
    by_bin = by_bin.sort_values(["period", "vol", "bin"], ascending=[True, False, True], kind="mergesort")
    vpoc = by_bin.drop_duplicates("period", keep="first").set_index("period")

    all_period = (sub["open_time"] // period_ms) * period_ms
    rng = sub.assign(period=all_period).groupby("period", sort=True).agg(
        high=("high", "max"), low=("low", "min"), minutes=("open_time", "size"),
    )
    rng["vpoc"] = vpoc["bin"]
    rng["vpoc_vol"] = vpoc["vol"]
    return rng


def seed_footprint_naked(tracker, df: pd.DataFrame | None, ref_ms: int, *, timeframes: dict[str, int], tick: float) -> dict[str, int]:
    """Mutates ``tracker`` with the naked history at ``ref_ms``; returns naked counts per TF."""
    counts = {tf: 0 for tf in timeframes}
    if df is None or df.empty or ref_ms <= 0:
        return counts
    closed = df[df["open_time"] < ref_ms]
    for tf, secs in timeframes.items():
        period_ms = int(secs) * 1000
        current_start = (ref_ms // period_ms) * period_ms
        lookback = LOOKBACK_DAYS.get(tf)
        sub = closed if lookback is None else closed[closed["open_time"] >= current_start - lookback * _DAY_MS]
        if sub.empty:
            continue
        table = _bar_vpocs(sub, period_ms, tick)
        tol = tracker._get_tolerance(tf)
        expected = period_ms // 60_000
        for start, row in table.iterrows():
            start = int(start)
            lo, hi = float(row["low"]), float(row["high"])
            close_dt = datetime.fromtimestamp((start + period_ms) / 1000.0, tz=timezone.utc)
            for v in tracker._vpocs.get(tf, []):
                if not v["visited"] and lo <= v["price"] * (1 + tol) and hi >= v["price"] * (1 - tol):
                    v["visited"] = True
                    v["visited_at"] = close_dt
            if start >= current_start:
                continue  # current bar: touches only
            if row["minutes"] < _MIN_COMPLETENESS * expected or pd.isna(row["vpoc"]) or row["vpoc"] <= 0:
                continue
            tracker.add_vpoc(timeframe=tf, vpoc_price=float(row["vpoc"]),
                             vpoc_volume=float(row["vpoc_vol"]), bar_close_time=close_dt)
            tracker.increment_bars(tf)
        counts[tf] = sum(1 for v in tracker._vpocs.get(tf, []) if not v["visited"])
    return counts
