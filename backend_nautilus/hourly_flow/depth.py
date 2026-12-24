"""Bounded streaming reconstruction of passive L2 depth per UTC hour (S3/S4).

Reads the same recorded `depth_l2_raw` diff/checkpoint Parquet format as
`backend/recorder/depth_l2_reconstructor.py`, but keeps only one checkpoint seed
and the current book in memory (a forward pass from the last checkpoint, never
a full range load). One shard file is opened, read and closed at a time.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import math
import os
import re
import bisect
import weakref

import numpy as np
import pyarrow.parquet as pq

from .config import (
    BANDS, HOUR_MS, SAMPLE_INTERVAL_MS, MIN_BAND_VALID_FRACTION,
    STALE_AFTER_MS, SYMBOL,
)
from .trades import TradeActivity

_SHARD_RE = re.compile(r"^(\d{13})-(\d{13})\.")
_DIFF_COLS = ("timestamp", "U", "u", "pu", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys")
_CKPT_COLS = ("timestamp", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys", "last_u")
_CHECKPOINT_LOOKBACK_MS = 6 * HOUR_MS


@dataclass
class _Checkpoint:
    ts: int
    last_u: int
    bids: dict[float, float]
    asks: dict[float, float]


def _depth_base(data_root: str | Path, provider: str) -> Path:
    root = Path(data_root)
    if provider == "live":
        return root / "data" / SYMBOL / "depth_l2_raw"
    if provider == "cryptohftdata":
        return root / "results" / "data-recovery" / "historical" / "cryptohftdata" / SYMBOL / "depth_l2_raw"
    raise ValueError(f"unsupported depth provider: {provider!r}")


def _dates_between(start_ms: int, end_ms: int) -> list[str]:
    if end_ms < start_ms:
        start_ms, end_ms = end_ms, start_ms
    d = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).date()
    last = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).date()
    out = []
    while d <= last:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _shard_range(name: str) -> tuple[int, int] | None:
    m = _SHARD_RE.match(name)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _list_kind_files(base: Path, kind: str, lo: int, hi: int) -> list[tuple[int, int, Path]]:
    """List shard/legacy parquet files for `kind` overlapping [lo, hi]."""
    found: list[tuple[int, int, Path]] = []
    root = base / kind
    if not root.is_dir():
        return found
    for date_str in _dates_between(lo, hi):
        legacy = root / f"{date_str}.parquet"
        if legacy.is_file():
            found.append((-(1 << 62), 1 << 62, legacy))
        day_dir = root / date_str
        if not day_dir.is_dir():
            continue
        try:
            names = sorted(os.listdir(day_dir))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".parquet") or name.startswith(".") or name.startswith("tmp"):
                continue
            rng = _shard_range(name)
            if rng is not None:
                a, b = rng
                if b < lo or a > hi:
                    continue
                found.append((a, b, day_dir / name))
            else:
                # Unparseable filenames are read anyway (bounded by row filter).
                found.append((-(1 << 62), 1 << 62, day_dir / name))
    found.sort(key=lambda item: (item[0], str(item[2])))
    return found


def _close_pf(pf) -> None:
    close = getattr(pf, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _row_checkpoint(batch, idx: int) -> _Checkpoint:
    def col(name):
        return batch.column(batch.schema.get_field_index(name))[idx].as_py()
    ts = int(col("timestamp"))
    last_u = col("last_u")
    last_u = int(last_u) if last_u is not None and not (isinstance(last_u, float) and math.isnan(last_u)) else -1
    bp = col("bid_prices") or []
    bq = col("bid_qtys") or []
    ap = col("ask_prices") or []
    aq = col("ask_qtys") or []
    bids = {float(p): float(q) for p, q in zip(bp, bq)}
    asks = {float(p): float(q) for p, q in zip(ap, aq)}
    return _Checkpoint(ts=ts, last_u=last_u, bids=bids, asks=asks)


def _scan_checkpoint_file(path: Path, lo: int, hi: int, *, want: str) -> _Checkpoint | None:
    try:
        pf = pq.ParquetFile(path)
    except Exception:
        return None
    best: _Checkpoint | None = None
    try:
        for batch in pf.iter_batches(batch_size=8, columns=list(_CKPT_COLS)):
            ts_arr = batch.column(batch.schema.get_field_index("timestamp")).to_numpy(zero_copy_only=False)
            if len(ts_arr) == 0:
                continue
            mask = (ts_arr >= lo) & (ts_arr <= hi)
            idxs = np.flatnonzero(mask)
            if len(idxs) == 0:
                continue
            if want == "latest":
                # compare (timestamp, last_u)
                lu_arr = batch.column(batch.schema.get_field_index("last_u")).to_numpy(zero_copy_only=False)
                order = np.lexsort((lu_arr[idxs], ts_arr[idxs]))
                idx = int(idxs[order[-1]])
                ts = int(ts_arr[idx]); lu = int(lu_arr[idx]) if not _isna(lu_arr[idx]) else -1
                key = (ts, lu)
                if best is None or key > (best.ts, best.last_u):
                    best = _row_checkpoint(batch, idx)
            else:
                lu_arr = batch.column(batch.schema.get_field_index("last_u")).to_numpy(zero_copy_only=False)
                order = np.lexsort((lu_arr[idxs], ts_arr[idxs]))
                idx = int(idxs[order[0]])
                ts = int(ts_arr[idx]); lu = int(lu_arr[idx]) if not _isna(lu_arr[idx]) else -1
                key = (ts, lu)
                if best is None or key < (best.ts, best.last_u):
                    best = _row_checkpoint(batch, idx)
    except Exception:
        return best
    finally:
        _close_pf(pf)
    return best


def _isna(v) -> bool:
    try:
        return v is None or bool(math.isnan(float(v)))
    except Exception:
        return False


def _find_checkpoint(base: Path, *, target_ts: int, lo: int, want: str) -> _Checkpoint | None:
    files = _list_kind_files(base, "checkpoint", lo, target_ts)
    if want == "latest":
        candidates = list(reversed(files))
        best: _Checkpoint | None = None
        for a, b, path in candidates:
            if best is not None and b < best.ts:
                continue
            cp = _scan_checkpoint_file(path, lo, target_ts, want="latest")
            if cp is not None and (best is None or (cp.ts, cp.last_u) > (best.ts, best.last_u)):
                best = cp
            # Once we found a checkpoint in a shard, earlier shards cannot beat it
            # unless their filename range reaches past it.
            if best is not None and a <= best.ts and b >= best.ts:
                # keep scanning only files whose range may overlap best
                continue
            if best is not None and b < best.ts:
                break
        return best
    candidates = files
    best = None
    for a, b, path in candidates:
        if best is not None and a > best.ts:
            break
        cp = _scan_checkpoint_file(path, lo, target_ts, want="earliest")
        if cp is not None and (best is None or (cp.ts, cp.last_u) < (best.ts, best.last_u)):
            best = cp
    return best


def _apply_level_side(book: dict[float, float], prices, qtys) -> bool:
    changed = False
    for p, q in zip(prices, qtys):
        pf = float(p); qf = float(q)
        if qf == 0.0:
            if book.pop(pf, None) is not None:
                changed = True
        else:
            if book.get(pf) != qf:
                book[pf] = qf
                changed = True
    return changed


def _iter_diff_rows(base: Path, lo: int, hi: int):
    """Yield (ts, U, u, pu, bid_prices, bid_qtys, ask_prices, ask_qtys) in time order.

    Files are processed one at a time and closed after the read; files that
    appear/disappear/corrupt during a read are skipped.
    """
    files = _list_kind_files(base, "diff", lo, hi)
    for _, _, path in files:
        try:
            pf = pq.ParquetFile(path)
        except Exception:
            continue
        try:
            for batch in pf.iter_batches(batch_size=32, columns=list(_DIFF_COLS)):
                d = batch.to_pydict()
                ts_arr = d["timestamp"]
                if not ts_arr:
                    continue
                order = [i for i, t in enumerate(ts_arr) if lo <= int(t) <= hi]
                if not order:
                    continue
                order.sort(key=lambda i: (int(ts_arr[i]), int(d["u"][i]), int(d["U"][i]), int(d["pu"][i])))
                for i in order:
                    yield (
                        int(ts_arr[i]), int(d["U"][i]), int(d["u"][i]), int(d["pu"][i]),
                        d["bid_prices"][i] or [], d["bid_qtys"][i] or [],
                        d["ask_prices"][i] or [], d["ask_qtys"][i] or [],
                    )
        except Exception:
            pass
        finally:
            _close_pf(pf)


def _load_declared(base: Path, lo: int, hi: int):
    reports = base / "reports"
    if not reports.is_dir():
        return None
    try:
        from backend.recorder.depth_l2_gaps import DeclaredDepthCuts
        days = _dates_between(lo, hi + 86_400_000)
        declared = DeclaredDepthCuts(str(base), days, [])
        return declared if declared else None
    except Exception:
        return None


def _band_sums(bids: dict[float, float], asks: dict[float, float]):
    """Compute mid, reach flags and band sums for BANDS; returns None if empty."""
    if not bids or not asks:
        return None
    best_bid = max(bids)
    best_ask = min(asks)
    mid = (best_bid + best_ask) / 2.0
    if not (mid > 0):
        return None
    min_bid = min(bids)
    max_ask = max(asks)
    limits_b = [mid * (1.0 - p / 100.0) for p in BANDS]
    limits_a = [mid * (1.0 + p / 100.0) for p in BANDS]
    sums_b = [0.0, 0.0, 0.0, 0.0]
    sums_a = [0.0, 0.0, 0.0, 0.0]
    # limits_b descending (0.99, 0.98, 0.97, 0.95)
    for p, q in bids.items():
        if p >= limits_b[0]:
            sums_b[0] += q; sums_b[1] += q; sums_b[2] += q; sums_b[3] += q
        elif p >= limits_b[1]:
            sums_b[1] += q; sums_b[2] += q; sums_b[3] += q
        elif p >= limits_b[2]:
            sums_b[2] += q; sums_b[3] += q
        elif p >= limits_b[3]:
            sums_b[3] += q
    for p, q in asks.items():
        if p <= limits_a[0]:
            sums_a[0] += q; sums_a[1] += q; sums_a[2] += q; sums_a[3] += q
        elif p <= limits_a[1]:
            sums_a[1] += q; sums_a[2] += q; sums_a[3] += q
        elif p <= limits_a[2]:
            sums_a[2] += q; sums_a[3] += q
        elif p <= limits_a[3]:
            sums_a[3] += q
    reach_b = [min_bid <= lim for lim in limits_b]
    reach_a = [max_ask >= lim for lim in limits_a]
    return mid, sums_b, sums_a, reach_b, reach_a


@dataclass
class _Sample:
    ts: int
    band_valid: dict[int, bool]
    band_bid: dict[int, float]
    band_ask: dict[int, float]
    base_valid: bool
    reasons: tuple[str, ...]
    reach_failed: bool


_LOSS_FRACTION = 0.75


def _prepare_checkpoints(base: Path, lo: int, hi: int):
    """Metadata for all checkpoint rows in range, sorted by (ts, last_u).

    Only int columns are read in this pass (tiny). Full checkpoint list columns
    are read once per shard later, one shard at a time.
    """
    meta = []
    for a, b, path in _list_kind_files(base, "checkpoint", lo, hi):
        try:
            table = pq.read_table(path, columns=["timestamp", "last_u"])
            ts_list = table["timestamp"].to_pylist()
            lu_list = table["last_u"].to_pylist()
        except Exception:
            continue
        for row_idx, (ts, lu) in enumerate(zip(ts_list, lu_list)):
            if ts is None:
                continue
            try:
                tsi = int(ts)
            except Exception:
                continue
            if tsi < lo or tsi > hi:
                continue
            try:
                lui = int(lu) if lu is not None and not _isna(lu) else -1
            except Exception:
                lui = -1
            meta.append((tsi, lui, str(path), row_idx))
    meta.sort(key=lambda item: (item[0], item[1]))
    # Deduplicate exact (ts,last_u) rows from overlapping/requeued shards.
    dedup = []
    seen = set()
    for item in meta:
        key = (item[0], item[1])
        if key in seen:
            continue
        seen.add(key)
        dedup.append(item)
    return dedup


def _row_from_table(table, row_idx: int) -> _Checkpoint | None:
    try:
        ts = int(table.column(table.schema.get_field_index("timestamp"))[row_idx].as_py())
        lu_raw = table.column(table.schema.get_field_index("last_u"))[row_idx].as_py()
        last_u = int(lu_raw) if lu_raw is not None and not _isna(lu_raw) else -1
        bp = table.column(table.schema.get_field_index("bid_prices"))[row_idx].as_py() or []
        bq = table.column(table.schema.get_field_index("bid_qtys"))[row_idx].as_py() or []
        ap = table.column(table.schema.get_field_index("ask_prices"))[row_idx].as_py() or []
        aq = table.column(table.schema.get_field_index("ask_qtys"))[row_idx].as_py() or []
        bids = {float(p): float(q) for p, q in zip(bp, bq)}
        asks = {float(p): float(q) for p, q in zip(ap, aq)}
        return _Checkpoint(ts=ts, last_u=last_u, bids=bids, asks=asks)
    except Exception:
        return None


class _TableCache:
    """Small LRU of loaded Parquet tables (file handles are closed by read_table)."""
    def __init__(self, max_items: int = 2):
        self.max_items = max_items
        self._items: dict[str, object] = {}
        self._order: list[str] = []

    def get(self, path: str):
        key = str(path)
        if key in self._items:
            try:
                self._order.remove(key)
            except ValueError:
                pass
            self._order.append(key)
            return self._items[key]
        try:
            table = pq.read_table(key)
        except Exception:
            return None
        self._items[key] = table
        self._order.append(key)
        while len(self._order) > self.max_items:
            old = self._order.pop(0)
            self._items.pop(old, None)
        return table


def _iter_diff_rows_between(base: Path, lo: int, hi: int, cache: _TableCache):
    """Yield (ts,U,u,pu,bp,bq,ap,aq) for rows in [lo, hi], sorted."""
    if hi < lo:
        return
    rows = []
    for _, _, path in _list_kind_files(base, "diff", lo, hi):
        table = cache.get(str(path))
        if table is None:
            continue
        try:
            ts_arr = table.column(table.schema.get_field_index("timestamp")).to_numpy(zero_copy_only=False)
            idxs = np.flatnonzero((ts_arr >= lo) & (ts_arr <= hi))
            if len(idxs) == 0:
                continue
            cols = {name: table.column(table.schema.get_field_index(name)) for name in _DIFF_COLS}
            for i in idxs:
                i = int(i)
                rows.append((
                    int(ts_arr[i]),
                    int(cols["U"][i].as_py()),
                    int(cols["u"][i].as_py()),
                    int(cols["pu"][i].as_py()) if cols["pu"][i].as_py() is not None else -1,
                    cols["bid_prices"][i].as_py() or [],
                    cols["bid_qtys"][i].as_py() or [],
                    cols["ask_prices"][i].as_py() or [],
                    cols["ask_qtys"][i].as_py() or [],
                ))
        except Exception:
            continue
    rows.sort(key=lambda r: (r[0], r[2], r[1], r[3]))
    last_key = None
    for row in rows:
        key = (row[0], row[1], row[2], row[3])
        if key == last_key:
            continue
        last_key = key
        yield row


def compute_depth_hour(data_root: str | Path, hour_start_ms: int, *,
                       now_ms: int | None = None, closed: bool = True,
                       trade_activity: TradeActivity | None = None,
                       provider: str = "live", yield_callback=None) -> dict:
    base = _depth_base(data_root, provider)
    hour_start = int(hour_start_ms)
    target_end = hour_start + HOUR_MS if closed else int(now_ms if now_ms is not None else hour_start + HOUR_MS)
    lo_window = hour_start - _CHECKPOINT_LOOKBACK_MS
    declared = _load_declared(base, lo_window, target_end)

    cp_meta = _prepare_checkpoints(base, lo_window, target_end)
    cp_ts = [m[0] for m in cp_meta]
    seed_idx = bisect.bisect_right(cp_ts, hour_start) - 1
    seed_meta = cp_meta[seed_idx] if seed_idx >= 0 else None
    data_exists = bool(cp_meta)

    sample_times = [hour_start + i * SAMPLE_INTERVAL_MS for i in range(120)]
    cp_cache = _TableCache(max_items=1)
    diff_cache = _TableCache(max_items=1)
    samples: list[_Sample] = []

    activity_ts = trade_activity.timestamps if trade_activity is not None else np.empty(0, dtype=np.int64)
    activity_px = trade_activity.prices if trade_activity is not None else np.empty(0, dtype=np.float64)
    if len(activity_ts) and np.any(np.diff(activity_ts) < 0):
        order = np.argsort(activity_ts, kind="stable")
        activity_ts = activity_ts[order]
        if len(activity_px) == len(order):
            activity_px = activity_px[order]

    def has_trade_between(a: int, b: int) -> bool:
        if len(activity_ts) == 0:
            return False
        left = int(np.searchsorted(activity_ts, a, side="right"))
        right = int(np.searchsorted(activity_ts, b, side="right"))
        return right > left

    def last_trade_price_at(ts: int) -> tuple[int, float] | None:
        if len(activity_ts) == 0 or len(activity_px) != len(activity_ts):
            return None
        idx = int(np.searchsorted(activity_ts, ts, side="right")) - 1
        if idx < 0:
            return None
        return int(activity_ts[idx]), float(activity_px[idx])

    prev_sample_ts: int | None = None
    prev_book: tuple[dict[float, float], dict[float, float]] | None = None
    rolling_max_levels = 0
    loss_latch_level = 0
    max_as_of: int | None = cp_meta[-1][0] if cp_meta and cp_meta[-1][0] <= target_end else None
    extracted_cp_cache: dict[int, _Checkpoint | None] = {}

    # Track per-sample latest checkpoint metadata index.
    cp_indices = []
    for st in sample_times:
        if st > target_end:
            cp_indices.append(-1)
            continue
        idx = bisect.bisect_right(cp_ts, st) - 1
        cp_indices.append(idx)

    for si, sample_ts in enumerate(sample_times):
        if sample_ts > target_end:
            break
        if yield_callback is not None:
            yield_callback()
        cp_idx = cp_indices[si]
        cp = None
        if cp_idx >= 0:
            if cp_idx in extracted_cp_cache:
                cp = extracted_cp_cache[cp_idx]
            else:
                meta = cp_meta[cp_idx]
                table = cp_cache.get(meta[2])
                cp = _row_from_table(table, meta[3]) if table is not None else None
                # keep only the most recent extracted checkpoint row
                extracted_cp_cache.clear()
                extracted_cp_cache[cp_idx] = cp
        if cp is None:
            # seed unavailable for this sample
            reasons = ("no_seed",)
            samples.append(_Sample(
                ts=sample_ts, band_valid={p: False for p in BANDS},
                band_bid={p: 0.0 for p in BANDS}, band_ask={p: 0.0 for p in BANDS},
                base_valid=False, reasons=reasons, reach_failed=False))
            if prev_sample_ts is not None:
                prev_sample_ts = sample_ts
            continue

        book_bids = dict(cp.bids)
        book_asks = dict(cp.asks)
        gap_flag = False
        last_data_ts = cp.ts
        prev_u = cp.last_u if cp.last_u >= 0 else None
        for ts, U, u, pu, bp, bq, ap, aq in _iter_diff_rows_between(
                base, cp.ts, sample_ts, diff_cache):
            if cp.last_u >= 0 and u <= cp.last_u:
                continue
            if cp.last_u < 0 and ts <= cp.ts:
                continue
            if prev_u is not None and pu != -1 and pu != prev_u:
                gap_flag = True
            _apply_level_side(book_bids, bp, bq)
            _apply_level_side(book_asks, ap, aq)
            prev_u = u
            if ts > last_data_ts:
                last_data_ts = ts
        if last_data_ts > (max_as_of or 0):
            max_as_of = last_data_ts

        reasons: list[str] = []
        base_valid = True
        if declared is not None:
            try:
                if declared.gap_at(sample_ts, cp.ts) or declared.cold_at(sample_ts, cp.ts):
                    base_valid = False
                    reasons.append("declared_gap")
            except Exception:
                pass
        if gap_flag:
            base_valid = False
            reasons.append("gap")
        if sample_ts - last_data_ts > STALE_AFTER_MS:
            base_valid = False
            reasons.append("stale")
        if not book_bids or not book_asks:
            base_valid = False
            reasons.append("no_book")

        total_levels = len(book_bids) + len(book_asks)
        if rolling_max_levels > 0 and total_levels < rolling_max_levels * _LOSS_FRACTION:
            if loss_latch_level == 0:
                loss_latch_level = rolling_max_levels
        if loss_latch_level > 0:
            if total_levels >= loss_latch_level:
                loss_latch_level = 0
            else:
                base_valid = False
                reasons.append("loss")
        if total_levels > rolling_max_levels:
            rolling_max_levels = total_levels

        if prev_sample_ts is not None and prev_book is not None and len(activity_ts) > 0:
            if has_trade_between(prev_sample_ts, sample_ts):
                if book_bids == prev_book[0] and book_asks == prev_book[1]:
                    base_valid = False
                    reasons.append("frozen")

        mid = None
        sums_b = [0.0] * 4
        sums_a = [0.0] * 4
        reach_b = [False] * 4
        reach_a = [False] * 4
        if book_bids and book_asks:
            band = _band_sums(book_bids, book_asks)
            if band is not None:
                mid, sums_b, sums_a, reach_b, reach_a = band
        if mid is None:
            base_valid = False
            if "no_book" not in reasons:
                reasons.append("no_book")
        else:
            trade = last_trade_price_at(sample_ts)
            if trade is not None and trade[1] > 0 and sample_ts - trade[0] <= 120_000:
                if abs(mid - trade[1]) / trade[1] > 0.002:
                    base_valid = False
                    reasons.append("mid_mismatch")

        band_valid = {}
        band_bid = {}
        band_ask = {}
        reach_failed = False
        for j, pct in enumerate(BANDS):
            reached = bool(reach_b[j] and reach_a[j])
            if not reached:
                reach_failed = True
            valid = bool(base_valid and reached)
            band_valid[pct] = valid
            band_bid[pct] = float(sums_b[j]) if valid else 0.0
            band_ask[pct] = float(sums_a[j]) if valid else 0.0
        samples.append(_Sample(
            ts=sample_ts, band_valid=band_valid, band_bid=band_bid, band_ask=band_ask,
            base_valid=base_valid, reasons=tuple(reasons), reach_failed=reach_failed))
        prev_sample_ts = sample_ts
        prev_book = (book_bids, book_asks)

    # Include raw timestamps after the last 30s grid point up to target_end so
    # developing-hour depth_as_of reflects the latest recorded row.
    last_grid = sample_times[-1]
    if target_end >= hour_start:
        last_grid_idx = min(119, max(0, (target_end - hour_start) // SAMPLE_INTERVAL_MS))
        last_grid = sample_times[last_grid_idx]
        try:
            for ts, U, u, pu, bp, bq, ap, aq in _iter_diff_rows_between(
                    base, last_grid, target_end, diff_cache):
                if max_as_of is None or ts > max_as_of:
                    max_as_of = ts
        except Exception:
            pass
    as_of = max_as_of
    if not closed:
        if as_of is None or as_of < hour_start:
            expected_samples = 0
        else:
            anchor = min(target_end, as_of - 1 if as_of >= target_end else as_of)
            expected_samples = min(120, max(0, (min(anchor, hour_start + HOUR_MS - 1) - hour_start) // SAMPLE_INTERVAL_MS + 1))
        samples = [s for s in samples if as_of is not None and s.ts <= as_of]
        if len(samples) > expected_samples:
            samples = samples[:expected_samples]
    else:
        expected_samples = 120

    need = int(math.ceil(expected_samples * MIN_BAND_VALID_FRACTION)) if expected_samples > 0 else 0
    valid_counts = {p: 0 for p in BANDS}
    sum_bid = {p: 0.0 for p in BANDS}
    sum_ask = {p: 0.0 for p in BANDS}
    for s in samples:
        for p in BANDS:
            if s.band_valid[p]:
                valid_counts[p] += 1
                sum_bid[p] += s.band_bid[p]
                sum_ask[p] += s.band_ask[p]

    depth = {}
    band_available = {}
    for p in BANDS:
        if expected_samples > 0 and valid_counts[p] >= need and valid_counts[p] > 0:
            bid = sum_bid[p] / valid_counts[p]
            ask = sum_ask[p] / valid_counts[p]
            denom = bid + ask
            imb = (bid - ask) / denom if denom > 0 else None
            depth[p] = {"bid": float(bid), "ask": float(ask), "imbalance": float(imb) if imb is not None else None}
            band_available[p] = True
        else:
            depth[p] = {"bid": None, "ask": None, "imbalance": None}
            band_available[p] = False

    diag = {
        "expected_samples": int(expected_samples),
        "evaluated_samples": len(samples),
        "valid_samples_by_band": valid_counts,
        "loss_samples": sum(1 for s in samples if "loss" in s.reasons),
        "reach_failed_samples": sum(1 for s in samples if s.reach_failed),
        "frozen_samples": sum(1 for s in samples if "frozen" in s.reasons),
        "mid_mismatch_samples": sum(1 for s in samples if "mid_mismatch" in s.reasons),
        "gap_samples": sum(1 for s in samples if "gap" in s.reasons),
        "stale_samples": sum(1 for s in samples if "stale" in s.reasons),
        "tail_missing_samples": max(0, expected_samples - len(samples)),
        "declared_gap_samples": sum(1 for s in samples if "declared_gap" in s.reasons),
    }

    freshness_age = target_end - as_of if as_of is not None else None
    if not data_exists and not samples:
        status = "missing"
    elif not data_exists:
        status = "missing"
    elif freshness_age is not None and freshness_age > STALE_AFTER_MS:
        status = "stale"
    elif expected_samples == 0 or len(samples) == 0:
        status = "missing"
    elif all("no_seed" in s.reasons for s in samples):
        status = "missing"
    elif diag["loss_samples"] > 0 or (
        diag["reach_failed_samples"] > 0 and not any(band_available.values())
    ):
        status = "reseeding"
    elif diag["frozen_samples"] > 0 and not any(band_available.values()):
        status = "stale"
    elif (
        any(not band_available[p] for p in BANDS)
        or diag["reach_failed_samples"] > 0
        or diag["frozen_samples"] > 0
        or diag["mid_mismatch_samples"] > 0
        or diag["gap_samples"] > 0
        or diag["declared_gap_samples"] > 0
        or diag["tail_missing_samples"] > 0
        or len(samples) < expected_samples
    ):
        status = "partial"
    else:
        status = "ok"

    result = {
        "depth": depth,
        "depth_status": status,
        "depth_as_of": int(as_of) if as_of is not None else None,
        "diag": diag,
    }
    cp_cache._items.clear()
    cp_cache._order.clear()
    diff_cache._items.clear()
    diff_cache._order.clear()
    try:
        import pyarrow as _pa
        _pa.default_memory_pool().release_unused()
    except Exception:
        pass
    return result
