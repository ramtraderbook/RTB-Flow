"""Causal per-second L2 window features for the zone-trigger research study."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
from typing import Iterable, Iterator

from backend.recorder.depth_l2_gaps import DeclaredDepthCuts
from backend_nautilus.analysis.book_shock.core import INTERVAL_MS
from backend_nautilus.analysis.book_shock.runner import _iter_l2_frames

MAX_CHUNK_MS = 20 * 60 * 1000
BAND_BPS = (5, 10, 25)
LARGEST_BAND_BPS = 25
LARGEST_AGE_CAP_S = 120.0
TRAILING_SECONDS = (10, 60)
BACKOFFSET_BPS = 10_000.0
NAN = float("nan")

COLUMNS = (
    "ts_ms", "mid", "spread_bps",
    "bid_depth_5bps", "ask_depth_5bps", "imbalance_5bps",
    "bid_depth_10bps", "ask_depth_10bps", "imbalance_10bps",
    "bid_depth_25bps", "ask_depth_25bps", "imbalance_25bps",
    "bid_largest_price", "bid_largest_qty", "bid_largest_age_s",
    "ask_largest_price", "ask_largest_qty", "ask_largest_age_s",
    "bid_depth_10bps_change_10s", "ask_depth_10bps_change_10s",
    "bid_depth_10bps_change_60s", "ask_depth_10bps_change_60s",
    "usable",
)


def _resolve_roots(l2_root: Path) -> tuple[Path, Path]:
    """Accept either a data root containing btcusdt/depth_l2_raw or the raw dir."""
    root = Path(l2_root)
    if (root / "btcusdt" / "depth_l2_raw").is_dir():
        return root, root / "btcusdt" / "depth_l2_raw"
    if (root.name.lower() == "depth_l2_raw" and root.is_dir()
            and (root / "diff").is_dir() and (root / "checkpoint").is_dir()):
        if root.parent.name.lower() != "btcusdt":
            raise ValueError(f"depth_l2_raw must live under btcusdt/: {root}")
        return root.parent.parent, root
    raise ValueError(f"L2 root must contain btcusdt/depth_l2_raw: {root}")


def _validate_windows(windows: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    validated: list[tuple[int, int]] = []
    for window in windows:
        try:
            start_ms, end_ms = window
        except (TypeError, ValueError) as exc:
            raise ValueError("each window must be a [start_ms, end_ms] pair") from exc
        if (type(start_ms) is not int or type(end_ms) is not int
                or start_ms % INTERVAL_MS or end_ms % INTERVAL_MS):
            raise ValueError("window boundaries must be integer whole UTC seconds")
        if start_ms > end_ms:
            raise ValueError("window start must not be after end")
        validated.append((start_ms, end_ms))
    return validated


def _resolve_chunk_ms(chunk_ms: int | None) -> int:
    value = MAX_CHUNK_MS if chunk_ms is None else chunk_ms
    if (type(value) is not int or isinstance(value, bool) or value <= 0
            or value > MAX_CHUNK_MS):
        raise ValueError(f"chunk_ms must be a positive integer <= {MAX_CHUNK_MS}")
    return value


def _report_days(start_ms: int, end_ms: int) -> list[str]:
    start_day = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).date()
    end_day = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).date()
    days: list[str] = []
    day = start_day - timedelta(days=1)
    last = end_day + timedelta(days=1)
    while day <= last:
        days.append(day.isoformat())
        day += timedelta(days=1)
    return days


def _valid_book(snapshot: dict) -> tuple[dict[float, float], dict[float, float]] | None:
    bids = snapshot.get("bids")
    asks = snapshot.get("asks")
    if not isinstance(bids, dict) or not isinstance(asks, dict) or not bids or not asks:
        return None
    for book in (bids, asks):
        for price, qty in book.items():
            if (type(price) not in (int, float) or type(qty) not in (int, float)
                    or not math.isfinite(price) or not math.isfinite(qty)
                    or price <= 0 or qty <= 0):
                return None
    if max(bids) >= min(asks):
        return None
    return bids, asks


def _empty_row(ts_ms: int, usable: bool = False) -> dict:
    row = {name: NAN for name in COLUMNS if name not in ("ts_ms", "usable")}
    row["ts_ms"] = ts_ms
    row["usable"] = usable
    return row


def _largest(book: dict[float, float], lower: float, upper: float,
             mid: float) -> tuple[float, float] | None:
    best_key: tuple[float, float, float] | None = None
    best: tuple[float, float] | None = None
    for price, qty in book.items():
        if price < lower or price > upper:
            continue
        key = (-qty, abs(price - mid), price)
        if best_key is None or key < best_key:
            best_key = key
            best = (price, qty)
    return best


def _feature_row(ts_ms: int, snapshot: dict, first_seen: dict[str, dict[float, int]]
                 ) -> tuple[dict, bool, dict[str, dict[float, int]]]:
    book = _valid_book(snapshot)
    if book is None:
        return _empty_row(ts_ms), False, {"bid": {}, "ask": {}}
    bids, asks = book
    best_bid, best_ask = max(bids), min(asks)
    mid = (best_bid + best_ask) / 2.0
    spread_bps = (best_ask - best_bid) / mid * BACKOFFSET_BPS
    if not math.isfinite(mid) or mid <= 0 or not math.isfinite(spread_bps):
        return _empty_row(ts_ms), False, {"bid": {}, "ask": {}}

    row = _empty_row(ts_ms, usable=True)
    row["mid"] = mid
    row["spread_bps"] = spread_bps
    lower = {bps: mid * (1.0 - bps / BACKOFFSET_BPS) for bps in BAND_BPS}
    upper = {bps: mid * (1.0 + bps / BACKOFFSET_BPS) for bps in BAND_BPS}
    bid_depth = {bps: 0.0 for bps in BAND_BPS}
    ask_depth = {bps: 0.0 for bps in BAND_BPS}
    for price, qty in bids.items():
        for bps in BAND_BPS:
            if price >= lower[bps]:
                bid_depth[bps] += qty
    for price, qty in asks.items():
        for bps in BAND_BPS:
            if price <= upper[bps]:
                ask_depth[bps] += qty
    for bps in BAND_BPS:
        bd, ad = bid_depth[bps], ask_depth[bps]
        total = bd + ad
        row[f"bid_depth_{bps}bps"] = bd
        row[f"ask_depth_{bps}bps"] = ad
        row[f"imbalance_{bps}bps"] = (bd - ad) / total if total > 0 else NAN

    updated_seen: dict[str, dict[float, int]] = {}
    for side, levels in (("bid", bids), ("ask", asks)):
        prior = first_seen[side]
        updated_seen[side] = {price: prior.get(price, ts_ms) for price in levels}
    for side, levels in (("bid", bids), ("ask", asks)):
        largest = _largest(levels, lower[LARGEST_BAND_BPS], upper[LARGEST_BAND_BPS], mid)
        if largest is not None:
            price, qty = largest
            row[f"{side}_largest_price"] = price
            row[f"{side}_largest_qty"] = qty
            row[f"{side}_largest_age_s"] = min(
                (ts_ms - updated_seen[side][price]) / 1000.0, LARGEST_AGE_CAP_S)
    return row, True, updated_seen


def _iter_window_rows(data_dir: Path, raw_dir: Path, start_ms: int, end_ms: int,
                      chunk_ms: int, safety_check) -> Iterator[dict]:
    cuts = DeclaredDepthCuts(str(raw_dir), _report_days(start_ms, end_ms), [])
    first_seen: dict[str, dict[float, int]] = {"bid": {}, "ask": {}}
    depth_history: dict[int, tuple[float, float]] = {}
    frames = _iter_l2_frames(
        data_dir, cuts, start_ms, end_ms, {}, set(), safety_check, chunk_ms, {})
    for frame in frames:
        ts_ms = frame.ts_ms
        raw = frame.snapshot
        if frame.flags:
            row, usable, first_seen = _empty_row(ts_ms), False, {"bid": {}, "ask": {}}
        else:
            row, usable, first_seen = _feature_row(ts_ms, raw, first_seen)
        bid10 = row["bid_depth_10bps"] if usable else NAN
        ask10 = row["ask_depth_10bps"] if usable else NAN
        for lag in TRAILING_SECONDS:
            previous = depth_history.get(ts_ms - lag * 1000)
            if previous is None or not usable:
                bid_change = ask_change = NAN
            else:
                bid_change = bid10 - previous[0] if math.isfinite(previous[0]) else NAN
                ask_change = ask10 - previous[1] if math.isfinite(previous[1]) else NAN
            row[f"bid_depth_10bps_change_{lag}s"] = bid_change
            row[f"ask_depth_10bps_change_{lag}s"] = ask_change
        depth_history[ts_ms] = (bid10, ask10)
        yield row


def iter_l2_window_rows(l2_root: Path, windows: Iterable[tuple[int, int]], *,
                        chunk_ms: int | None = None,
                        safety_check=lambda: None) -> Iterator[dict]:
    """Yield one causal feature row per second for each inclusive [start, end] window."""
    data_dir, raw_dir = _resolve_roots(Path(l2_root))
    validated = _validate_windows(windows)
    resolved_chunk_ms = _resolve_chunk_ms(chunk_ms)
    for start_ms, end_ms in validated:
        safety_check()
        yield from _iter_window_rows(
            data_dir, raw_dir, start_ms, end_ms, resolved_chunk_ms, safety_check)


def l2_window_rows(l2_root: Path, windows: Iterable[tuple[int, int]], *,
                   chunk_ms: int | None = None,
                   safety_check=lambda: None) -> list[dict]:
    """Return all causal feature rows for the requested windows."""
    return list(iter_l2_window_rows(
        l2_root, windows, chunk_ms=chunk_ms, safety_check=safety_check))


__all__ = [
    "BAND_BPS", "COLUMNS", "LARGEST_AGE_CAP_S", "LARGEST_BAND_BPS", "MAX_CHUNK_MS",
    "TRAILING_SECONDS",
    "iter_l2_window_rows", "l2_window_rows",
]
