"""Aggressive trade flow per UTC hour from recorded tape / aggTrades / footprint."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import math
import re

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from .config import HOUR_MS, DAY_MS, SYMBOL, TIER_USD

_SEG_RE = re.compile(r"^seg-(\d+)-(\d+)\.parquet$")


@dataclass
class TradeActivity:
    timestamps: np.ndarray
    prices: np.ndarray


@dataclass
class TradeHourResult:
    fields: dict
    activity: TradeActivity = field(default_factory=lambda: TradeActivity(
        np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)))


def _hour_field_names() -> tuple[str, ...]:
    return (
        "price_close",
        "buy_t0", "sell_t0", "buy_t1", "sell_t1",
        "buy_t2", "sell_t2", "buy_t3", "sell_t3",
        "large_net", "small_net", "total_net",
        "low20_buy", "low20_sell", "high20_buy", "high20_sell",
    )


def unknown_trade_fields() -> dict:
    out = {k: None for k in _hour_field_names()}
    out["trades_complete"] = False
    out["source"] = "none"
    return out


def _empty_trade_fields(source: str, covered: bool) -> dict:
    out = {k: 0.0 for k in _hour_field_names()}
    out["price_close"] = None
    out["trades_complete"] = bool(covered)
    out["source"] = source
    return out


def _extreme_sums(hours: np.ndarray, buckets: np.ndarray, buy: np.ndarray,
                  sell: np.ndarray, hour_values: list[int]) -> dict[int, tuple[float, float, float, float]]:
    out: dict[int, tuple[float, float, float, float]] = {}
    if len(hours) == 0:
        return out
    frame = pd.DataFrame({
        "hour": hours, "bucket": buckets, "buy": buy, "sell": sell,
    })
    grouped = frame.groupby(["hour", "bucket"], sort=False)[["buy", "sell"]].sum().reset_index()
    for hour, part in grouped.groupby("hour", sort=False):
        buckets_h = part["bucket"].to_numpy(dtype=np.float64)
        lo = float(buckets_h.min())
        hi = float(buckets_h.max())
        w = (hi - lo) * 0.2
        low = buckets_h <= lo + w
        high = buckets_h >= hi - w
        out[int(hour)] = (
            float(part["buy"].to_numpy()[low].sum()),
            float(part["sell"].to_numpy()[low].sum()),
            float(part["buy"].to_numpy()[high].sum()),
            float(part["sell"].to_numpy()[high].sum()),
        )
    return out


def _aggregate_raw_day(df: pd.DataFrame, day_start: int, hour_starts: list[int],
                       source: str) -> dict[int, TradeHourResult]:
    results: dict[int, TradeHourResult] = {}
    requested = set(int(h) for h in hour_starts)
    if df is None or len(df) == 0:
        for h in requested:
            results[h] = TradeHourResult(unknown_trade_fields())
        return results
    required_cols = {"agg_trade_id", "price", "quantity", "timestamp", "is_buyer_maker"}
    if not required_cols.issubset(df.columns):
        for h in requested:
            results[h] = TradeHourResult(unknown_trade_fields())
        return results
    try:
        frame = df[["agg_trade_id", "timestamp", "price", "quantity", "is_buyer_maker"]].copy()
        frame["agg_trade_id"] = pd.to_numeric(frame["agg_trade_id"], errors="coerce")
        frame["timestamp"] = pd.to_numeric(frame["timestamp"], errors="coerce")
        frame["price"] = pd.to_numeric(frame["price"], errors="coerce")
        frame["quantity"] = pd.to_numeric(frame["quantity"], errors="coerce")
        frame = frame.dropna(subset=["agg_trade_id", "timestamp", "price", "quantity"])
        frame["agg_trade_id"] = frame["agg_trade_id"].astype(np.int64)
        frame["timestamp"] = frame["timestamp"].astype(np.int64)
        frame["is_buyer_maker"] = frame["is_buyer_maker"].astype(bool)
        # Stable dedupe by agg_trade_id keeping the first occurrence.
        frame = frame.drop_duplicates(subset=["agg_trade_id"], keep="first")
    except Exception:
        for h in requested:
            results[h] = TradeHourResult(unknown_trade_fields())
        return results

    ts_all = frame["timestamp"].to_numpy(dtype=np.int64)
    day_end = day_start + DAY_MS
    in_day = (ts_all >= day_start) & (ts_all < day_end)
    frame = frame.loc[in_day]
    if len(frame):
        ts_all = frame["timestamp"].to_numpy(dtype=np.int64)
        # coverage for partial days (e.g. current tape day)
        min_ts = int(ts_all.min())
        max_ts = int(ts_all.max())
        full_day = source == "aggTrades"
    else:
        min_ts = max_ts = None
        full_day = source == "aggTrades"

    for h in sorted(requested):
        part = frame[(frame["timestamp"] >= h) & (frame["timestamp"] < h + HOUR_MS)]
        if len(part) == 0:
            covered = bool(full_day)
            if not covered and min_ts is not None:
                # covered if the hour overlaps the observed tape span
                covered = (max_ts >= h) and (min_ts < h + HOUR_MS)
            if not covered:
                results[h] = TradeHourResult(unknown_trade_fields())
                continue
            results[h] = TradeHourResult(_empty_trade_fields(source, True))
            continue

        ids = part["agg_trade_id"].to_numpy(dtype=np.int64)
        ts = part["timestamp"].to_numpy(dtype=np.int64)
        px = part["price"].to_numpy(dtype=np.float64)
        qty = part["quantity"].to_numpy(dtype=np.float64)
        maker = part["is_buyer_maker"].to_numpy(dtype=bool)
        finite = np.isfinite(px) & np.isfinite(qty) & (px > 0) & (qty >= 0)
        ids, ts, px, qty, maker = ids[finite], ts[finite], px[finite], qty[finite], maker[finite]
        if len(ids) == 0:
            results[h] = TradeHourResult(_empty_trade_fields(source, True))
            continue

        # chronological stable order for price_close / activity
        order = np.argsort(ts, kind="stable")
        ts_sorted = ts[order]
        max_ts = ts_sorted[-1]
        last_idx = order[np.flatnonzero(ts_sorted == max_ts)[-1]]
        price_close = float(px[last_idx])

        notional = px * qty
        tier = np.searchsorted(np.asarray(TIER_USD, dtype=np.float64), notional, side="right")
        tier = np.clip(tier, 0, 3)
        buy_mask = ~maker
        sell_mask = maker
        buy_t = np.zeros(4, dtype=np.float64)
        sell_t = np.zeros(4, dtype=np.float64)
        for t in range(4):
            m = tier == t
            if m.any():
                buy_t[t] = float(qty[m & buy_mask].sum())
                sell_t[t] = float(qty[m & sell_mask].sum())

        bucket = np.floor(px / 10.0 + 1e-9).astype(np.int64)
        ext = _extreme_sums(
            np.zeros(len(px), dtype=np.int64), bucket,
            np.where(buy_mask, qty, 0.0), np.where(sell_mask, qty, 0.0), [0])
        low_b, low_s, high_b, high_s = ext.get(0, (0.0, 0.0, 0.0, 0.0))

        unique_ids = np.unique(ids)
        complete = len(unique_ids) <= 1 or bool(np.all(np.diff(unique_ids) == 1))
        fields = {
            "price_close": price_close,
            "buy_t0": float(buy_t[0]), "sell_t0": float(sell_t[0]),
            "buy_t1": float(buy_t[1]), "sell_t1": float(sell_t[1]),
            "buy_t2": float(buy_t[2]), "sell_t2": float(sell_t[2]),
            "buy_t3": float(buy_t[3]), "sell_t3": float(sell_t[3]),
            "large_net": float((buy_t[2] + buy_t[3]) - (sell_t[2] + sell_t[3])),
            "small_net": float(buy_t[0] - sell_t[0]),
            "total_net": float(buy_t.sum() - sell_t.sum()),
            "low20_buy": float(low_b), "low20_sell": float(low_s),
            "high20_buy": float(high_b), "high20_sell": float(high_s),
            "trades_complete": bool(complete),
            "source": source,
        }
        order_by_ts = order
        activity = TradeActivity(
            timestamps=ts[order_by_ts].astype(np.int64),
            prices=px[order_by_ts].astype(np.float64),
        )
        results[h] = TradeHourResult(fields, activity)

    for h in requested - set(results):
        results[h] = TradeHourResult(unknown_trade_fields())
    return results


def _aggregate_footprint_day(root: Path, date_str: str, day_start: int,
                             hour_starts: list[int]) -> dict[int, TradeHourResult]:
    results: dict[int, TradeHourResult] = {}
    requested = set(int(h) for h in hour_starts)
    fp_dir = root / "results" / "research_data" / "btcusdt" / "footprint_1m"
    fp_path = fp_dir / f"{date_str}.fp.parquet"
    sz_path = fp_dir / f"{date_str}.sz.parquet"
    if not fp_path.is_file() or not sz_path.is_file():
        for h in requested:
            results[h] = TradeHourResult(unknown_trade_fields())
        return results
    try:
        fp = pd.read_parquet(fp_path)
        sz = pd.read_parquet(sz_path)
    except Exception:
        for h in requested:
            results[h] = TradeHourResult(unknown_trade_fields())
        return results
    # completeness declaration written by build_footprint.py: "<rows> <gaps>"
    complete_day = False
    done = fp_dir / f"{date_str}.done"
    if done.is_file():
        try:
            parts = done.read_text().strip().split()
            complete_day = len(parts) >= 2 and int(parts[1]) == 0
        except Exception:
            complete_day = False

    # tier quantities per hour from sz (minute resolution)
    buy_t = {h: np.zeros(4) for h in requested}
    sell_t = {h: np.zeros(4) for h in requested}
    price_close = {h: None for h in requested}
    if {"minute_ms"} <= set(sz.columns):
        for h in sorted(requested):
            part = sz[(sz["minute_ms"] >= h) & (sz["minute_ms"] < h + HOUR_MS)]
            for t in range(4):
                qb = f"q_buy_t{t}"
                qs = f"q_sell_t{t}"
                if qb in part.columns:
                    buy_t[h][t] = float(pd.to_numeric(part[qb], errors="coerce").fillna(0).sum())
                if qs in part.columns:
                    sell_t[h][t] = float(pd.to_numeric(part[qs], errors="coerce").fillna(0).sum())
    # extreme buckets from fp
    ext: dict[int, tuple[float, float, float, float]] = {}
    if {"minute_ms", "bucket", "buy", "sell"} <= set(fp.columns) and len(fp):
        hourly = ((fp["minute_ms"].to_numpy(dtype=np.int64) - day_start) // HOUR_MS).astype(np.int64)
        raw_ext = _extreme_sums(hourly, fp["bucket"].to_numpy(dtype=np.float64),
                                pd.to_numeric(fp["buy"], errors="coerce").fillna(0).to_numpy(dtype=np.float64),
                                pd.to_numeric(fp["sell"], errors="coerce").fillna(0).to_numpy(dtype=np.float64),
                                list(range(24)))
        ext = {day_start + int(idx) * HOUR_MS: val for idx, val in raw_ext.items()}
    for h in sorted(requested):
        has_data = bool(len(sz) and ((sz["minute_ms"] >= h) & (sz["minute_ms"] < h + HOUR_MS)).any()) or h in ext
        if not has_data:
            results[h] = TradeHourResult(unknown_trade_fields())
            continue
        lb, ls, hb, hs = ext.get(h, (0.0, 0.0, 0.0, 0.0))
        bt, st = buy_t[h], sell_t[h]
        fields = {
            "price_close": price_close[h],
            "buy_t0": float(bt[0]), "sell_t0": float(st[0]),
            "buy_t1": float(bt[1]), "sell_t1": float(st[1]),
            "buy_t2": float(bt[2]), "sell_t2": float(st[2]),
            "buy_t3": float(bt[3]), "sell_t3": float(st[3]),
            "large_net": float((bt[2] + bt[3]) - (st[2] + st[3])),
            "small_net": float(bt[0] - st[0]),
            "total_net": float(bt.sum() - st.sum()),
            "low20_buy": float(lb), "low20_sell": float(ls),
            "high20_buy": float(hb), "high20_sell": float(hs),
            "trades_complete": bool(complete_day),
            "source": "footprint_1m",
        }
        results[h] = TradeHourResult(fields)
    for h in requested - set(results):
        results[h] = TradeHourResult(unknown_trade_fields())
    return results


def _footprint_price_close(root: Path, date_str: str, hour_starts: list[int]) -> dict[int, float | None]:
    path = root / "data" / "btcusdt" / "klines_1m" / f"{date_str}.parquet"
    out = {h: None for h in hour_starts}
    if not path.is_file():
        return out
    try:
        df = pd.read_parquet(path)
        time_col = "open_time" if "open_time" in df.columns else df.columns[0]
        ts = df[time_col].astype("int64").to_numpy()
        close = df["close"].astype(float).to_numpy()
        for h in hour_starts:
            mask = (ts >= h) & (ts < h + HOUR_MS)
            if mask.any():
                idx = np.flatnonzero(mask)[-1]
                out[h] = float(close[idx])
    except Exception:
        pass
    return out


def _list_tape_segments(day_dir: Path, cache: dict | None = None) -> list[tuple[int, int, int, int, Path]]:
    """Return (first_id, last_id, ts_min, ts_max, path) for each segment."""
    if not day_dir.is_dir():
        return []
    result = []
    try:
        names = sorted(p.name for p in day_dir.iterdir() if p.is_file())
    except OSError:
        return []
    for name in names:
        if not name.endswith(".parquet") or name.startswith("."):
            continue
        m = _SEG_RE.match(name)
        if not m:
            continue
        path = day_dir / name
        try:
            st = path.stat()
        except OSError:
            continue
        ck = str(path)
        cached = cache.get(ck) if cache is not None else None
        if cached is not None and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
            result.append(cached[2])
            continue
        try:
            md = pq.ParquetFile(path).metadata
            idx = md.schema.names.index("timestamp")
            stats = md.row_group(0).column(idx).statistics
            if stats is None or not stats.has_min_max:
                t = pq.read_table(path, columns=["timestamp"])["timestamp"].to_numpy()
                ts_min, ts_max = int(t.min()), int(t.max())
            else:
                ts_min, ts_max = int(stats.min), int(stats.max)
            item = (int(m.group(1)), int(m.group(2)), ts_min, ts_max, path)
        except Exception:
            # file vanished or is being written/removed: tolerate
            if cache is not None:
                cache.pop(ck, None)
            continue
        if cache is not None:
            cache[ck] = (st.st_size, st.st_mtime_ns, item)
        result.append(item)
    result.sort(key=lambda x: (x[0], x[1]))
    return result


def _read_tape_frames(segments: list[tuple[int, int, int, int, Path]], hour_windows: list[tuple[int, int]]) -> pd.DataFrame | None:
    frames = []
    cols = ["agg_trade_id", "timestamp", "price", "quantity", "is_buyer_maker"]
    for _, _, ts_min, ts_max, path in segments:
        if not any(ts_max >= a and ts_min < b for a, b in hour_windows):
            continue
        try:
            frames.append(pd.read_parquet(path, columns=cols))
        except FileNotFoundError:
            continue
        except Exception:
            continue
    if not frames:
        return None
    return pd.concat(frames, ignore_index=True)


def compute_trade_day(data_root: str | Path, date_str: str, *,
                      hour_starts: list[int] | None = None,
                      cache: dict | None = None) -> dict[int, TradeHourResult]:
    root = Path(data_root)
    day_start = int(datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    if hour_starts is None:
        hour_starts = [day_start + i * HOUR_MS for i in range(24)]
    requested = [int(h) for h in hour_starts]
    tape_dir = root / "data" / SYMBOL / "aggTrades_tape" / date_str
    segments = _list_tape_segments(tape_dir, cache)
    if segments:
        windows = [(h, h + HOUR_MS) for h in requested]
        frame = _read_tape_frames(segments, windows)
        if frame is not None and len(frame):
            return _aggregate_raw_day(frame, day_start, requested, "tape")
        # tape directory existed but no overlapping rows -> fall through to older sources
    agg_path = root / "data" / SYMBOL / "aggTrades" / f"{date_str}.parquet"
    if agg_path.is_file():
        try:
            frame = pd.read_parquet(agg_path, columns=["agg_trade_id", "timestamp", "price", "quantity", "is_buyer_maker"])
        except Exception:
            frame = None
        if frame is not None:
            return _aggregate_raw_day(frame, day_start, requested, "aggTrades")
    out = _aggregate_footprint_day(root, date_str, day_start, requested)
    closes = _footprint_price_close(root, date_str, requested)
    for h, res in out.items():
        if res.fields.get("source") == "footprint_1m":
            res.fields["price_close"] = closes.get(h)
    return out


def compute_trade_hour_result(data_root: str | Path, date_str: str, hour_start_ms: int, *,
                              cache: dict | None = None) -> TradeHourResult:
    day = compute_trade_day(data_root, date_str, hour_starts=[hour_start_ms], cache=cache)
    return day.get(int(hour_start_ms), TradeHourResult(unknown_trade_fields()))


def compute_trade_hour(data_root: str | Path, date_str: str, hour_start_ms: int, *,
                       cache: dict | None = None) -> dict:
    return dict(compute_trade_hour_result(data_root, date_str, hour_start_ms, cache=cache).fields)
