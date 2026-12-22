"""Bounded read-only adapter for the BTC book-shock count-only pilot."""
from __future__ import annotations

import argparse
from bisect import bisect_right
import calendar
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import math
from pathlib import Path
import re
import sys

import numpy as np

from .core import (
    DEFAULT_STALE_MS, INTERVAL_MS, MAX_WINDOW_MS, SecondFrame, run_pilot,
)

AGG_BATCH_SIZE = 262_144
AGG_COLUMNS = ("price", "quantity", "timestamp", "is_buyer_maker")
_SHARD_RANGE_RE = re.compile(r"^(\d{13})-(\d{13})\.")


def _utc_midnight(day: date) -> int:
    return calendar.timegm((day.year, day.month, day.day, 0, 0, 0)) * 1000


def _parse_utc_second(text: str) -> int:
    try:
        parsed = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"UTC timestamp must be YYYY-MM-DDTHH:MM:SSZ: {text!r}") from exc
    return calendar.timegm(parsed.timetuple()) * 1000


def _validate_window(start_ms: int, end_ms: int) -> None:
    if start_ms % INTERVAL_MS or end_ms % INTERVAL_MS:
        raise ValueError("window must align to whole UTC seconds")
    if not (start_ms < end_ms):
        raise ValueError("window start must be before end")
    if end_ms - start_ms > MAX_WINDOW_MS:
        raise ValueError("bounded window must be at most 2 hours")


def _read_trade_buckets(agg_dir: Path, start_ms: int, end_ms: int):
    from pyarrow import types as arrow_types
    import pyarrow.parquet as pq

    buckets: dict[int, dict] = {}
    missing_days: set[str] = set()
    files: list[str] = []
    last_ts: int | None = None
    start_day = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).date()
    end_day = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).date()
    day = start_day
    while day <= end_day:
        path = agg_dir / f"{day.isoformat()}.parquet"
        if not path.is_file():
            missing_days.add(day.isoformat())
            day += timedelta(days=1)
            continue
        files.append(str(path.resolve()))
        try:
            reader = pq.ParquetFile(path)
            schema = reader.schema_arrow
            if not set(AGG_COLUMNS).issubset(schema.names):
                raise ValueError(f"{path}: expected aggTrades columns {', '.join(AGG_COLUMNS)}")
            for name in ("price", "quantity"):
                kind = schema.field(name).type
                if not (arrow_types.is_integer(kind) or arrow_types.is_floating(kind)):
                    raise ValueError(f"{path}: expected numeric aggTrades {name}")
            if not arrow_types.is_integer(schema.field("timestamp").type):
                raise ValueError(f"{path}: expected integer millisecond aggTrades timestamp")
            if not arrow_types.is_boolean(schema.field("is_buyer_maker").type):
                raise ValueError(f"{path}: expected boolean is_buyer_maker")
            for batch in reader.iter_batches(
                    batch_size=AGG_BATCH_SIZE, columns=list(AGG_COLUMNS), use_threads=False):
                if batch.num_rows == 0:
                    continue
                columns = {name: batch.column(batch.schema.get_field_index(name))
                           for name in AGG_COLUMNS}
                ts_col = columns["timestamp"]
                if ts_col.null_count:
                    raise ValueError(f"{path}: null aggTrades timestamp")
                price_col, qty_col = columns["price"], columns["quantity"]
                bm_col = columns["is_buyer_maker"]
                ts_arr = np.asarray(ts_col.to_numpy(zero_copy_only=False), dtype=np.int64)
                indices = np.flatnonzero((ts_arr > start_ms) & (ts_arr <= end_ms))
                for i in indices:
                    ts = int(ts_arr[i])
                    bucket_ts = ((ts + INTERVAL_MS - 1) // INTERVAL_MS) * INTERVAL_MS
                    bucket = buckets.setdefault(
                        bucket_ts, {"trades": {"ask": {}, "bid": {}}, "rejected": 0})
                    price = price_col[i].as_py()
                    qty = qty_col[i].as_py()
                    buyer_maker = bm_col[i].as_py()
                    if (type(price) not in (int, float) or not math.isfinite(price) or price <= 0
                            or type(qty) not in (int, float) or not math.isfinite(qty) or qty <= 0
                            or type(buyer_maker) is not bool):
                        bucket["rejected"] += 1
                        continue
                    if last_ts is not None and ts < last_ts:
                        bucket["rejected"] += 1
                        continue
                    last_ts = ts
                    side = "ask" if not buyer_maker else "bid"
                    levels = bucket["trades"][side]
                    price = float(price)
                    levels[price] = levels.get(price, Decimal(0)) + Decimal(str(qty))
        except (OSError, ValueError) as exc:
            if isinstance(exc, ValueError) and str(path) in str(exc):
                raise
            raise ValueError(f"cannot read aggTrades {path}: {exc}") from exc
        except Exception as exc:
            raise ValueError(f"cannot read aggTrades {path}: {exc}") from exc
        day += timedelta(days=1)
    return buckets, missing_days, sorted(files)


class _ContinuityAmbiguous(Exception):
    pass


def _raw_files(raw_dir: Path, kind: str, lo_ms: int, hi_ms: int) -> list[Path]:
    start_day = datetime.fromtimestamp(lo_ms / 1000, tz=timezone.utc).date()
    end_day = datetime.fromtimestamp(hi_ms / 1000, tz=timezone.utc).date()
    paths: list[Path] = []
    day = start_day
    while day <= end_day:
        day_str = day.isoformat()
        base = raw_dir / kind
        legacy = base / f"{day_str}.parquet"
        if legacy.is_file():
            paths.append(legacy)
        day_dir = base / day_str
        if day_dir.is_dir():
            try:
                names = sorted(day_dir.iterdir())
            except OSError:
                names = []
            for path in names:
                if path.suffix != ".parquet" or path.name.startswith("tmp"):
                    continue
                match = _SHARD_RANGE_RE.match(path.name)
                if match:
                    first_ts, last_ts = int(match.group(1)), int(match.group(2))
                    if last_ts < lo_ms or first_ts > hi_ms:
                        continue
                paths.append(path)
        day += timedelta(days=1)
    return paths


def _read_checkpoint_events(raw_dir: Path, lo_ms: int, hi_ms: int):
    import pyarrow.parquet as pq

    rows: list[tuple[int, int]] = []
    try:
        for path in _raw_files(raw_dir, "checkpoint", lo_ms, hi_ms):
            pf = pq.ParquetFile(path)
            names = pf.schema_arrow.names
            if not {"timestamp", "last_u"} <= set(names):
                raise _ContinuityAmbiguous()
            for batch in pf.iter_batches(
                    columns=["timestamp", "last_u"], batch_size=AGG_BATCH_SIZE,
                    use_threads=False):
                if batch.num_rows == 0:
                    continue
                ts_column = batch.column(batch.schema.get_field_index("timestamp"))
                lu_column = batch.column(batch.schema.get_field_index("last_u"))
                if ts_column.null_count or lu_column.null_count:
                    raise _ContinuityAmbiguous()
                ts_arr = np.asarray(ts_column.to_numpy(zero_copy_only=False), dtype=np.int64)
                indices = np.flatnonzero((ts_arr >= lo_ms) & (ts_arr <= hi_ms))
                for i in indices:
                    last_u = lu_column[i].as_py()
                    if type(last_u) is not int:
                        raise _ContinuityAmbiguous()
                    rows.append((int(ts_arr[i]), int(last_u)))
    except _ContinuityAmbiguous:
        raise
    except Exception as exc:
        raise _ContinuityAmbiguous() from exc
    rows.sort(key=lambda row: (row[0], row[1]))
    return rows


def _iter_diff_events(raw_dir: Path, lo_ms: int, hi_ms: int):
    import pyarrow.parquet as pq

    try:
        for path in _raw_files(raw_dir, "diff", lo_ms, hi_ms):
            pf = pq.ParquetFile(path)
            names = pf.schema_arrow.names
            if not {"timestamp", "U", "u", "pu"} <= set(names):
                raise _ContinuityAmbiguous()
            for batch in pf.iter_batches(
                    columns=["timestamp", "U", "u", "pu"],
                    batch_size=AGG_BATCH_SIZE, use_threads=False):
                if batch.num_rows == 0:
                    continue
                ts_col = batch.column(batch.schema.get_field_index("timestamp"))
                if ts_col.null_count:
                    raise _ContinuityAmbiguous()
                ts_arr = np.asarray(ts_col.to_numpy(zero_copy_only=False), dtype=np.int64)
                indices = np.flatnonzero((ts_arr >= lo_ms) & (ts_arr <= hi_ms))
                for i in indices:
                    ts = int(ts_arr[i])
                    big_u = batch.column(batch.schema.get_field_index("U"))[i].as_py()
                    u = batch.column(batch.schema.get_field_index("u"))[i].as_py()
                    pu = batch.column(batch.schema.get_field_index("pu"))[i].as_py()
                    if type(big_u) is not int or type(u) is not int:
                        raise _ContinuityAmbiguous()
                    if pu is None or (type(pu) is float and math.isnan(pu)):
                        pu = -1
                    elif type(pu) is not int:
                        raise _ContinuityAmbiguous()
                    yield ts, int(big_u), int(u), int(pu)
    except _ContinuityAmbiguous:
        raise
    except Exception as exc:
        raise _ContinuityAmbiguous() from exc


def _continuity_flags(raw_dir: Path, start_ms: int, end_ms: int,
                      lookahead_ms: int) -> dict[int, set[str]]:
    """Bounded diff-sequence continuity oracle (timestamps/u/pu only).

    For every frame T, prove that the next observed diff inside the bounded
    lookahead chains from the last observed diff/checkpoint baseline at T. A
    checkpoint after T is never proof; missing/ambiguous metadata fails closed.
    Future quantities/prices/sides are never read or applied.
    """
    frames = list(range(start_ms, end_ms + 1, INTERVAL_MS))
    fail_closed = {ts: {"truncated"} for ts in frames}
    pre_lo = start_ms - (DEFAULT_STALE_MS + lookahead_ms)
    cover_hi = end_ms + lookahead_ms
    try:
        cps = _read_checkpoint_events(raw_dir, pre_lo, cover_hi)
        cp_times = [row[0] for row in cps]
        diff_iter = iter(_iter_diff_events(raw_dir, pre_lo, cover_hi))
        last_dedup = None
        last_order = None

        def next_event():
            nonlocal last_dedup, last_order
            for row in diff_iter:
                ts, big_u, u, pu = row
                dedup = (ts, big_u, u, pu)
                order = (ts, u, big_u, pu)
                if last_dedup == dedup:
                    continue
                if last_order is not None and order < last_order:
                    raise _ContinuityAmbiguous()
                last_dedup = dedup
                last_order = order
                return row
            return None

        flags: dict[int, set[str]] = {}
        prev_diff = None
        nxt = next_event()
        for ts in frames:
            while nxt is not None and nxt[0] <= ts:
                prev_diff = nxt
                nxt = next_event()
            issues: set[str] = set()
            if nxt is None:
                issues.add("truncated")
            else:
                next_ts, _, next_u, next_pu = nxt
                cp_idx = bisect_right(cp_times, ts)
                if cp_idx < len(cps) and cps[cp_idx][0] <= next_ts:
                    issues.add("truncated")  # Checkpoint/reseed is not continuity proof.
                else:
                    cp = cps[cp_idx - 1] if cp_idx > 0 else None
                    baseline = None
                    if prev_diff is not None:
                        p_ts, _, p_u, _ = prev_diff
                        if cp is None:
                            baseline = p_u
                        else:
                            cp_ts, cp_last = cp
                            if p_ts > cp_ts:
                                baseline = p_u if (cp_last < 0 or p_u > cp_last) else cp_last
                            elif p_ts == cp_ts:
                                baseline = p_u if (cp_last >= 0 and p_u > cp_last) else cp_last
                            else:
                                baseline = cp_last
                    elif cp is not None:
                        baseline = cp[1]
                    if baseline is None or baseline < 0:
                        issues.add("truncated")
                    elif next_pu == -1 or next_u <= baseline:
                        issues.add("truncated")
                    elif next_pu != baseline:
                        issues.add("gap")
            if issues:
                flags[ts] = issues
        return flags
    except _ContinuityAmbiguous:
        return fail_closed


def _iter_l2_frames(l2_root: Path, cuts, start_ms: int, end_ms: int,
                    buckets: dict[int, dict], missing_days: set[str],
                    safety_check, chunk_ms: int, continuity_flags: dict[int, set[str]]):
    from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor

    reader = DepthL2Reconstructor(data_dir=str(l2_root), symbol="btcusdt")
    start_day = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).date()
    end_day = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).date()
    day = start_day
    while day <= end_day:
        midnight = _utc_midnight(day)
        day_end = midnight + 86_400_000
        day_start = max(start_ms, midnight)
        if day_start <= end_ms and day_start < day_end:
            first_chunk = midnight + ((day_start - midnight) // chunk_ms) * chunk_ms
            chunk_start = first_chunk
            while chunk_start <= end_ms and chunk_start < day_end:
                chunk_end = min(chunk_start + chunk_ms, day_end)
                reader.load(chunk_start, chunk_end)
                ts = max(start_ms, chunk_start)
                while ts <= end_ms and ts < chunk_end:
                    safety_check()
                    raw = reader.reconstruct_book_at(ts)
                    cp_ts = raw.get("checkpoint_ts")
                    valid_cp = cp_ts if type(cp_ts) is int and cp_ts >= 0 else -1
                    flags: set[str] = set()
                    if raw.get("gap"):
                        flags.add("gap")
                    if cuts is not None:
                        if cuts.gap_at(ts, valid_cp):
                            flags.add("gap")
                        if cuts.cold_at(ts, valid_cp):
                            flags.add("cold")
                        if cuts.crosses_boundary(ts - INTERVAL_MS, ts):
                            flags.add("seam")
                    if reader.has_reference_boundary(ts - INTERVAL_MS, ts):
                        flags.add("reseed")
                    if cp_ts is None or type(cp_ts) is not int:
                        flags.add("absent")
                    elif cp_ts == -1:
                        flags.add("absent")
                    elif ts - cp_ts > DEFAULT_STALE_MS:
                        flags.add("stale")
                    flags.update(continuity_flags.get(ts, ()))
                    day_str = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).date().isoformat()
                    if day_str in missing_days:
                        flags.add("missing_trades")
                    bucket = buckets.get(ts)
                    trades = bucket["trades"] if bucket else {"ask": {}, "bid": {}}
                    rejected = bucket["rejected"] if bucket else 0
                    yield SecondFrame(
                        ts_ms=ts,
                        snapshot=raw,
                        trades=trades,
                        flags=frozenset(flags),
                        rejected_trades=rejected,
                    )
                    ts += INTERVAL_MS
                chunk_start = chunk_end
        day += timedelta(days=1)


def run_bounded_pilot(l2_root: Path, agg_trades_dir: Path, start_ms: int, end_ms: int, *,
                      safety_check=lambda: None):
    """Run the bounded count-only pilot against read-only local inputs."""
    from backend.recorder.depth_l2_gaps import DeclaredDepthCuts
    from backend_nautilus.backtest.data_loader import _RAW_L2_SUB_WINDOW_MS

    _validate_window(start_ms, end_ms)
    if not l2_root.is_dir():
        raise ValueError(f"L2 root does not exist: {l2_root}")
    raw_dir = l2_root / "btcusdt" / "depth_l2_raw"
    if not raw_dir.is_dir():
        raise ValueError(f"depth_l2_raw directory does not exist: {raw_dir}")
    if not agg_trades_dir.is_dir():
        raise ValueError(f"aggTrades directory does not exist: {agg_trades_dir}")

    start_day = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).date()
    end_day = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).date()
    report_days = []
    day = start_day - timedelta(days=1)
    while day <= end_day + timedelta(days=1):
        report_days.append(day.isoformat())
        day += timedelta(days=1)
    cuts = DeclaredDepthCuts(str(raw_dir), report_days, [])
    buckets, missing_days, agg_files = _read_trade_buckets(agg_trades_dir, start_ms, end_ms)
    continuity = _continuity_flags(raw_dir, start_ms, end_ms, _RAW_L2_SUB_WINDOW_MS)
    result = run_pilot(
        _iter_l2_frames(l2_root, cuts, start_ms, end_ms, buckets, missing_days,
                        safety_check, _RAW_L2_SUB_WINDOW_MS, continuity),
        start_ms, end_ms, safety_check=safety_check,
    )
    result["evidence"] = {
        "read_only_inputs": True,
        "l2_root": str(l2_root.resolve()),
        "agg_trades_dir": str(agg_trades_dir.resolve()),
        "l2_reports_root": str((raw_dir / "reports").resolve()),
        "symbol": "btcusdt",
        "fidelity": "uncertified",
        "full_history_run": False,
        "outcomes_measured": False,
        "trades_simulated": False,
        "ranking_performed": False,
        "window_start_ms": start_ms,
        "window_end_ms": end_ms,
        "agg_trade_files": agg_files,
        "missing_agg_trade_days": sorted(missing_days),
    }
    return result


def cli_main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="book_shock_screen.py",
        description="Research-only count-only book-shock pilot (no outcomes, trades or ranking). "
                    "Reads local L2/aggTrades inputs read-only in a bounded UTC window.",
        epilog="Exit codes: 0 report written, 2 invalid inputs/IO error, 3 memory abort.",
    )
    parser.add_argument("--l2-root", required=True, type=Path,
                        help="Read-only root containing btcusdt/depth_l2_raw/{diff,checkpoint,reports}.")
    parser.add_argument("--agg-trades-dir", required=True, type=Path,
                        help="Read-only directory containing YYYY-MM-DD.parquet aggTrades files.")
    parser.add_argument("--start", required=True, help="UTC start inclusive boundary YYYY-MM-DDTHH:MM:SSZ.")
    parser.add_argument("--end", required=True, help="UTC end inclusive boundary YYYY-MM-DDTHH:MM:SSZ (max +2h).")
    parser.add_argument("--out", type=Path, help="New JSON report path; must not exist or be inside inputs.")
    parser.add_argument("--min-free-ram-gb", type=float, default=15.0,
                        help="Abort below this available RAM floor in GiB.")
    parser.add_argument("--max-rss-gb", type=float, default=5.0,
                        help="Abort above this process RSS ceiling in GiB.")
    parser.add_argument("--low-priority", action="store_true",
                        help="Run at below-normal CPU priority where supported.")
    args = parser.parse_args(argv)
    try:
        from backend_nautilus.analysis.edge_scan.safety import (
            InsufficientMemory, MemoryGuard, lower_priority,
        )
        start_ms = _parse_utc_second(args.start)
        end_ms = _parse_utc_second(args.end)
        _validate_window(start_ms, end_ms)
        for name in ("min_free_ram_gb", "max_rss_gb"):
            value = getattr(args, name)
            if not math.isfinite(value) or value < 0 or (name == "max_rss_gb" and value == 0):
                raise ValueError(f"invalid --{name.replace('_', '-')}")
        l2_root = args.l2_root.resolve()
        agg_dir = args.agg_trades_dir.resolve()
        if not l2_root.is_dir() or not (l2_root / "btcusdt" / "depth_l2_raw").is_dir():
            raise ValueError(f"L2 root must contain btcusdt/depth_l2_raw: {l2_root}")
        if not agg_dir.is_dir():
            raise ValueError(f"aggTrades directory does not exist: {agg_dir}")
        if args.out is None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            out = (Path("results/book_shock_screen") / f"book_shock_{stamp}.json").resolve()
        else:
            out = args.out.resolve()
        protected = [l2_root, agg_dir]
        data_root = Path("data").resolve()
        if data_root.exists():
            protected.append(data_root)
        if any(out.is_relative_to(root) for root in protected):
            raise ValueError(f"output cannot be inside a read-only input root: {out}")
        if out.exists():
            raise ValueError(f"output must be a new file: {out}")
        if args.low_priority:
            lower_priority()
        with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
            report = run_bounded_pilot(
                l2_root, agg_dir, start_ms, end_ms, safety_check=guard.check)
            payload = json.dumps(report, indent=2, sort_keys=True) + "\n"
            guard.check()
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("x", encoding="utf-8") as file:
                file.write(payload)
        print(f"tentative={report['tentative_shocks']} "
              f"classified={report['classified']} out={out}")
        return 0
    except InsufficientMemory as exc:
        print(f"book_shock_screen: {exc}", file=sys.stderr)
        return 3
    except MemoryError:
        print("book_shock_screen: memory allocation failed; scan aborted", file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(f"book_shock_screen: error: {exc}", file=sys.stderr)
        return 2
