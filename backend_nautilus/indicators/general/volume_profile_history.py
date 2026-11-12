"""Seed helpers for VolumeProfileActor built from CLOSED 1m klines (issue #270).

Pure functions (no Nautilus, no wall clock): given a 1m klines DataFrame and a
reference instant ``ref_ms`` (the replay/live start), they return

- the closed 1m klines inside the CURRENT calendar 4h bar / UTC day / ISO week
  (``current_bar_klines``) — never a rolling tail, never a forming minute;
- the naked VPOC lists a continuously running tracker would hold at ``ref_ms``
  (``naked_vpoc_history``), reconstructing each past period's VPOC from 1m
  klines with the SAME binning as ``_VPCalculator.seed_from_klines`` (typical
  price floored to the $10 tick, lowest price wins ties) and replaying, period
  by period, the tracker's order of operations: remove VPOCs touched by any
  1m candle of the period (each candle's own [low, high], so price gaps between
  candles never count as touches), then add the closing period's VPOC with the
  FIFO cap.

A 1m candle is "closed" at ``ref_ms`` only if ``open_time + 60_000 <= ref_ms``.
The naked reconstruction is an approximation of the live trade-by-trade tracker
at 1-minute resolution.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

import numpy as np
import pandas as pd

MINUTE_MS = 60_000
_H4_MS = 4 * 3_600_000
_DAY_MS = 86_400_000
_WEEK_MS = 7 * _DAY_MS
# 1970-01-01 is a Thursday; ISO weeks start Monday 00:00 UTC (= epoch + 4 days).
_WEEK_OFFSET_MS = 4 * _DAY_MS

# Naked categories produced live by VolumeProfileCalculator.update_trade
# (monthly is never produced live, so it is never seeded).
_CATEGORY_TF = {"4h": "4h", "daily": "1D", "weekly": "1W"}
_CATEGORY_PERIOD_MS = {"4h": _H4_MS, "daily": _DAY_MS, "weekly": _WEEK_MS}
_MIN_COMPLETENESS = 0.95  # a period needs >= 95% of its 1m klines to form a VPOC


def _period_start(ts, period_ms: int, offset_ms: int = 0):
    return ((ts - offset_ms) // period_ms) * period_ms + offset_ms


def bar_start_ms(tf: str, ts_ms: int) -> int:
    """Start of the calendar bar containing ``ts_ms`` (4h, 1D, 1W Monday)."""
    if tf == "4h":
        return int(_period_start(ts_ms, _H4_MS))
    if tf == "1D":
        return int(_period_start(ts_ms, _DAY_MS))
    if tf == "1W":
        return int(_period_start(ts_ms, _WEEK_MS, _WEEK_OFFSET_MS))
    raise ValueError(f"unsupported tf {tf!r}")


def closed_minutes(df: pd.DataFrame | None, ref_ms: int) -> pd.DataFrame | None:
    """1m candles fully closed at ``ref_ms`` (never the forming minute), sorted."""
    if df is None or df.empty:
        return df
    out = df[df["open_time"] + MINUTE_MS <= ref_ms]
    return out.sort_values("open_time", kind="mergesort")


def current_bar_klines(df: pd.DataFrame | None, ref_ms: int) -> dict[str, list[dict]]:
    """Closed 1m klines in [bar_start, ref_ms) for 4h/1D/1W."""
    out: dict[str, list[dict]] = {"4h": [], "1D": [], "1W": []}
    if df is None or df.empty or ref_ms <= 0:
        return out
    closed = closed_minutes(df, ref_ms)
    for tf in out:
        start = bar_start_ms(tf, ref_ms)
        sel = closed[closed["open_time"] >= start]
        out[tf] = [
            {"high": float(h), "low": float(lo), "close": float(c), "volume": float(v), "timestamp": int(t)}
            for t, h, lo, c, v in zip(sel["open_time"], sel["high"], sel["low"], sel["close"], sel["volume"])
        ]
    return out


def _vpoc_by_period(closed: pd.DataFrame, period_ms: int, offset_ms: int, tick: float) -> pd.DataFrame:
    """Per period: minutes, total volume and VPOC (typical-price bins, lowest wins ties)."""
    d = closed[["open_time", "high", "low", "close", "volume"]].copy()
    d["period"] = _period_start(d["open_time"], period_ms, offset_ms)
    agg = d.groupby("period", sort=True).agg(minutes=("open_time", "size"), volume=("volume", "sum"))
    valid = d[(d["high"] > 0) & (d["low"] > 0) & (d["close"] > 0) & (d["volume"] > 0)]
    tp = (valid["high"] + valid["low"] + valid["close"]) / 3.0
    bins = pd.DataFrame({"period": valid["period"].to_numpy(), "bin": (tp // tick * tick).to_numpy(),
                         "vol": valid["volume"].to_numpy()})
    by_bin = bins.groupby(["period", "bin"], sort=True)["vol"].sum().reset_index()
    by_bin = by_bin.sort_values(["period", "vol", "bin"], ascending=[True, False, True], kind="mergesort")
    agg["vpoc"] = by_bin.drop_duplicates("period", keep="first").set_index("period")["bin"]
    return agg


def _touched_mask(prices: np.ndarray, tol_pct: np.ndarray, lows: np.ndarray, highs: np.ndarray) -> np.ndarray:
    """For each level, did ANY candle's own [low, high] come within tolerance?"""
    if prices.size == 0 or lows.size == 0:
        return np.zeros(prices.size, dtype=bool)
    lo_band = prices * (1.0 - tol_pct)
    hi_band = prices * (1.0 + tol_pct)
    return ((lows[None, :] <= hi_band[:, None]) & (highs[None, :] >= lo_band[:, None])).any(axis=1)


def naked_vpoc_history(
    df: pd.DataFrame | None,
    ref_ms: int,
    *,
    tick: float,
    caps: dict[str, int],
    tolerance: Callable[[str, float], float],
) -> dict[str, list[dict]]:
    """Naked VPOC lists per category as a continuous tracker would hold them at ref_ms.

    ``tolerance(tf, price)`` is the tracker's absolute tolerance (USD).
    """
    out: dict[str, list[dict]] = {c: [] for c in _CATEGORY_TF}
    if df is None or df.empty or ref_ms <= 0:
        return out
    closed = closed_minutes(df, ref_ms)
    if closed.empty:
        return out
    times = closed["open_time"].to_numpy()
    lows = closed["low"].to_numpy(dtype=float)
    highs = closed["high"].to_numpy(dtype=float)
    for category, tf in _CATEGORY_TF.items():
        period_ms = _CATEGORY_PERIOD_MS[category]
        offset = _WEEK_OFFSET_MS if category == "weekly" else 0
        table = _vpoc_by_period(closed, period_ms, offset, tick)
        expected_minutes = period_ms // MINUTE_MS
        current_start = int(_period_start(ref_ms, period_ms, offset))
        naked: list[dict] = []
        for start, row in table.iterrows():
            start = int(start)
            if naked:
                i0, i1 = np.searchsorted(times, [start, start + period_ms])
                prices = np.array([v["price"] for v in naked], dtype=float)
                tol_pct = np.array([tolerance(tf, p) / p for p in prices], dtype=float)
                hit = _touched_mask(prices, tol_pct, lows[i0:i1], highs[i0:i1])
                naked = [v for v, h in zip(naked, hit) if not h]
            if start >= current_start:
                continue  # current (open) period: touches only, its VPOC is not formed yet
            if row["minutes"] < _MIN_COMPLETENESS * expected_minutes or pd.isna(row["vpoc"]):
                continue
            if len(naked) >= caps[category]:
                naked.pop(0)
            dt = datetime.fromtimestamp(start / 1000, tz=timezone.utc)
            naked.append({
                "price": round(float(row["vpoc"]), 2),
                "timeframe": tf,
                "date_formed": dt.strftime("%Y-%m-%d %H:%M" if tf == "4h" else "%Y-%m-%d"),
                "volume": round(float(row["volume"]), 2),
            })
        out[category] = naked
    return out


def ohlcv_from_minutes(closed: pd.DataFrame, start_ms: int) -> dict | None:
    """Running OHLCV bar from closed 1m candles with open_time >= start_ms (None if empty)."""
    if closed is None or closed.empty:
        return None
    sel = closed[closed["open_time"] >= start_ms]
    if sel.empty:
        return None
    return {"open": float(sel["open"].iloc[0]), "high": float(sel["high"].max()),
            "low": float(sel["low"].min()), "close": float(sel["close"].iloc[-1]),
            "volume": float(sel["volume"].sum()), "timestamp": int(start_ms)}


def daily_refresh_windows(
    bars_1h: list[dict], bars_1d: list[dict], day_start_ms: int,
) -> tuple[list[dict], list[dict]]:
    """Closed 1h bars (last 720) and closed 1d bars before ``day_start_ms``."""
    h = [b for b in bars_1h if b["timestamp"] + 3_600_000 <= day_start_ms]
    d = [b for b in bars_1d if b["timestamp"] + _DAY_MS <= day_start_ms]
    return h[-720:], d


__all__ = [
    "bar_start_ms",
    "closed_minutes",
    "current_bar_klines",
    "daily_refresh_windows",
    "naked_vpoc_history",
    "ohlcv_from_minutes",
]
