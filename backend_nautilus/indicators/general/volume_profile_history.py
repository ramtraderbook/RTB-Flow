"""Seed helpers for VolumeProfileActor built from CLOSED 1m klines (issue #270).

Pure functions (no Nautilus, no wall clock): given a 1m klines DataFrame and a
reference instant ``ref_ms`` (the replay start), they return

- the closed 1m klines inside the CURRENT calendar 4h bar / UTC day / ISO week
  (``current_bar_klines``) — never a rolling tail, never the forming bar;
- the naked VPOC lists a continuously running tracker would hold at ``ref_ms``
  (``naked_vpoc_history``), reconstructing each past period's VPOC from 1m
  klines with the SAME binning as ``_VPCalculator.seed_from_klines`` (typical
  price floored to the $10 tick, lowest price wins ties) and replaying, period
  by period, the tracker's order of operations: remove touched VPOCs first,
  then add the closing period's VPOC with the FIFO cap.

The naked reconstruction is an approximation of the live trade-by-trade
tracker at 1-minute resolution; it is used because the alternative (empty lists
at every chunk start) is certainly wrong for weekly VPOCs (cap 12 weeks) beyond
the 60-day warmup.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

import pandas as pd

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


def _period_start(ts: pd.Series | int, period_ms: int, offset_ms: int = 0):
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


def _closed(df: pd.DataFrame, ref_ms: int) -> pd.DataFrame:
    return df[df["open_time"] < ref_ms]


def current_bar_klines(df: pd.DataFrame | None, ref_ms: int) -> dict[str, list[dict]]:
    """Closed 1m klines in [bar_start, ref_ms) for 4h/1D/1W."""
    out: dict[str, list[dict]] = {"4h": [], "1D": [], "1W": []}
    if df is None or df.empty or ref_ms <= 0:
        return out
    closed = _closed(df, ref_ms)
    for tf in out:
        start = bar_start_ms(tf, ref_ms)
        sel = closed[closed["open_time"] >= start]
        out[tf] = [
            {"high": float(h), "low": float(lo), "close": float(c), "volume": float(v), "timestamp": int(t)}
            for t, h, lo, c, v in zip(sel["open_time"], sel["high"], sel["low"], sel["close"], sel["volume"])
        ]
    return out


def _period_table(closed: pd.DataFrame, period_ms: int, offset_ms: int, tick: float) -> pd.DataFrame:
    """One row per period: start, high, low, minutes, total volume, VPOC (typical-price bins)."""
    d = closed[["open_time", "high", "low", "close", "volume"]].copy()
    d["period"] = _period_start(d["open_time"], period_ms, offset_ms)
    agg = d.groupby("period", sort=True).agg(
        high=("high", "max"), low=("low", "min"), minutes=("open_time", "size"), volume=("volume", "sum"),
    )
    valid = d[(d["high"] > 0) & (d["low"] > 0) & (d["close"] > 0) & (d["volume"] > 0)]
    tp = (valid["high"] + valid["low"] + valid["close"]) / 3.0
    bins = pd.DataFrame({
        "period": valid["period"].to_numpy(),
        "bin": (tp // tick * tick).to_numpy(),
        "vol": valid["volume"].to_numpy(),
    })
    by_bin = bins.groupby(["period", "bin"], sort=True)["vol"].sum().reset_index()
    # max volume per period; ties -> lowest price (bins sorted ascending, keep first max)
    by_bin = by_bin.sort_values(["period", "vol", "bin"], ascending=[True, False, True], kind="mergesort")
    vpoc = by_bin.drop_duplicates("period", keep="first").set_index("period")["bin"]
    agg["vpoc"] = vpoc
    return agg


def naked_vpoc_history(
    df: pd.DataFrame | None,
    ref_ms: int,
    *,
    tick: float,
    caps: dict[str, int],
    tolerance: Callable[[str, float], float],
) -> dict[str, list[dict]]:
    """Naked VPOC lists per category as a continuous tracker would hold them at ref_ms."""
    out: dict[str, list[dict]] = {c: [] for c in _CATEGORY_TF}
    if df is None or df.empty or ref_ms <= 0:
        return out
    closed = _closed(df, ref_ms)
    if closed.empty:
        return out
    for category, tf in _CATEGORY_TF.items():
        period_ms = _CATEGORY_PERIOD_MS[category]
        offset = _WEEK_OFFSET_MS if category == "weekly" else 0
        table = _period_table(closed, period_ms, offset, tick)
        expected_minutes = period_ms // 60_000
        current_start = int(_period_start(ref_ms, period_ms, offset))
        naked: list[dict] = []
        for start, row in table.iterrows():
            start = int(start)
            # 1) touches during this period remove earlier VPOCs (tracker checks before adding)
            lo, hi = float(row["low"]), float(row["high"])
            naked = [v for v in naked if not (lo - tolerance(tf, v["price"]) <= v["price"] <= hi + tolerance(tf, v["price"]))]
            if start >= current_start:
                continue  # current (open) period: touches only, its VPOC is not formed yet
            # 2) the closing period's VPOC is added with the FIFO cap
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


def daily_refresh_windows(
    bars_1h: list[dict], bars_1d: list[dict], day_start_ms: int,
) -> tuple[list[dict], list[dict]]:
    """Closed 1h bars (last 720) and closed 1d bars before ``day_start_ms``."""
    h = [b for b in bars_1h if b["timestamp"] + 3_600_000 <= day_start_ms]
    d = [b for b in bars_1d if b["timestamp"] + _DAY_MS <= day_start_ms]
    return h[-720:], d


__all__ = [
    "bar_start_ms",
    "current_bar_klines",
    "daily_refresh_windows",
    "naked_vpoc_history",
]
