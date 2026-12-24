"""Assemble one hourly record from aggressive trades + passive depth."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .config import HOUR_MS, BANDS
from .depth import compute_depth_hour
from .store import missing_row
from .trades import compute_trade_hour_result


def assemble_row(hour_start: int, *, closed: bool, trade_result, depth_result: dict,
                 provider: str) -> dict:
    hour_start = (int(hour_start) // HOUR_MS) * HOUR_MS
    tf = trade_result.fields
    row = missing_row(hour_start, closed=closed)
    for key in (
        "price_close",
        "buy_t0", "sell_t0", "buy_t1", "sell_t1",
        "buy_t2", "sell_t2", "buy_t3", "sell_t3",
        "large_net", "small_net", "total_net",
        "low20_buy", "low20_sell", "high20_buy", "high20_sell",
    ):
        row[key] = tf.get(key)
    row["trades_complete"] = bool(tf.get("trades_complete", False))
    row["source"] = tf.get("source") or "none"
    depth = depth_result["depth"]
    for p in BANDS:
        row[f"depth_{p}_bid"] = depth[p]["bid"]
        row[f"depth_{p}_ask"] = depth[p]["ask"]
        row[f"depth_{p}_imbalance"] = depth[p]["imbalance"]
    row["depth_status"] = depth_result["depth_status"]
    row["depth_as_of"] = depth_result["depth_as_of"]
    row["depth_source"] = provider
    return row


def build_hour(data_root: str | Path, ts_ms: int, *, closed: bool, now_ms: int | None = None,
               provider: str = "live", trade_cache: dict | None = None,
               yield_callback=None) -> dict:
    hour_start = (int(ts_ms) // HOUR_MS) * HOUR_MS
    date_str = datetime.fromtimestamp(hour_start / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    trade_result = compute_trade_hour_result(data_root, date_str, hour_start, cache=trade_cache)
    depth_result = compute_depth_hour(
        data_root, hour_start, now_ms=now_ms, closed=closed,
        trade_activity=trade_result.activity, provider=provider,
        yield_callback=yield_callback,
    )
    return assemble_row(hour_start, closed=closed, trade_result=trade_result,
                        depth_result=depth_result, provider=provider)
