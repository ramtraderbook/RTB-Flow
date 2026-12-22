#!/usr/bin/env python
"""Bounded one-day benchmark for causal L2 zone-trigger window features (research only)."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUT_BASE = Path("D:/RTB-Flow/results/setup_lab/l2_zone_trigger_bench")
INTERVAL_MS = 1000
WINDOW_MS = 3 * 60 * 1000
BATCH_ROWS = 4096


def _utc_windows_for_day(day: date, data_dir: Path, extra_klines_dir: Path | None):
    from backend_nautilus.analysis.setup_lab.source import (
        MINUTE_MS, MINUTES, MarketSource, start_ms,
    )
    from backend_nautilus.analysis.setup_lab.volume_profile import (
        complete_bars, profile_levels,
    )

    source = MarketSource(data_dir, extra_klines_dir)
    previous = source.day(day - timedelta(days=1))
    if not complete_bars(previous.bars, MINUTES):
        raise ValueError(f"prior UTC day profile is incomplete: {day - timedelta(days=1)}")
    vah, val, vpoc = profile_levels(previous.bars)
    levels = tuple(sorted({level for level in (vah, val, vpoc) if math.isfinite(level)}))
    if len(levels) != 3:
        raise ValueError(f"prior UTC day profile levels are not finite: {(vah, val, vpoc)}")
    market = source.day(day)
    day_start = start_ms(day)
    windows: list[tuple[int, int]] = []
    for minute in range(MINUTES):
        high, low = float(market.bars[minute, 1]), float(market.bars[minute, 2])
        if not (math.isfinite(high) and math.isfinite(low)):
            continue
        if any(low <= level <= high for level in levels):
            close_second_ms = day_start + minute * MINUTE_MS + MINUTE_MS - INTERVAL_MS
            windows.append((close_second_ms - WINDOW_MS, close_second_ms))
    return windows, (vah, val, vpoc)


def run_benchmark(l2_root: Path, data_dir: Path, extra_klines_dir: Path | None,
                  day: date, out: Path, *, min_free_ram_gb: float = 15.0,
                  max_rss_gb: float = 5.0, max_seconds: float = 2400.0,
                  low_priority: bool = False) -> dict:
    import pyarrow as pa
    import pyarrow.parquet as pq

    from backend_nautilus.analysis.edge_scan.safety import (
        InsufficientMemory, MemoryGuard, lower_priority, process_rss_bytes,
    )
    from backend_nautilus.analysis.setup_lab.l2_windows import (
        COLUMNS, MAX_CHUNK_MS, iter_l2_window_rows,
    )

    if max_seconds <= 0:
        raise ValueError("max-seconds must be positive")
    out = out.resolve()
    base = DEFAULT_OUT_BASE.resolve()
    if not out.is_relative_to(base):
        raise ValueError(f"output must be under {base}: {out}")
    if out.exists():
        raise ValueError(f"output must be a new directory: {out}")
    inputs = [l2_root.resolve(), data_dir.resolve()]
    if extra_klines_dir is not None:
        inputs.append(extra_klines_dir.resolve())
    if any(out.is_relative_to(path) for path in inputs):
        raise ValueError(f"output cannot be inside an input root: {out}")

    if low_priority:
        lower_priority()
    windows, levels = _utc_windows_for_day(day, data_dir, extra_klines_dir)
    started = time.perf_counter()
    peak_rss = process_rss_bytes()
    row_count = 0
    usable_rows = 0
    schema = pa.schema([
        (name, pa.bool_() if name == "usable"
         else pa.int64() if name == "ts_ms" else pa.float64())
        for name in COLUMNS
    ])
    out.mkdir(parents=True, exist_ok=False)
    parquet_path = out / "rows.parquet"

    with MemoryGuard(min_free_ram_gb, max_rss_gb) as guard:
        def safety_check() -> None:
            nonlocal peak_rss
            elapsed = time.perf_counter() - started
            if elapsed > max_seconds:
                raise InsufficientMemory(
                    f"time budget {max_seconds:g}s exceeded after {row_count} rows")
            guard.check()
            peak_rss = max(peak_rss, process_rss_bytes())

        safety_check()
        with pq.ParquetWriter(parquet_path, schema, compression="snappy") as writer:
            batch: list[dict] = []
            for row in iter_l2_window_rows(
                    l2_root, windows, chunk_ms=MAX_CHUNK_MS, safety_check=safety_check):
                batch.append(row)
                row_count += 1
                usable_rows += int(bool(row["usable"]))
                if len(batch) >= BATCH_ROWS:
                    table = pa.Table.from_pylist(batch, schema=schema)
                    writer.write_table(table)
                    batch.clear()
            if batch:
                writer.write_table(pa.Table.from_pylist(batch, schema=schema))
        safety_check()
    wall_seconds = time.perf_counter() - started
    peak_rss = max(peak_rss, process_rss_bytes())
    parquet_bytes = parquet_path.stat().st_size
    summary = {
        "day": day.isoformat(),
        "l2_root": str(l2_root.resolve()),
        "data_dir": str(data_dir.resolve()),
        "extra_klines_dir": None if extra_klines_dir is None else str(extra_klines_dir.resolve()),
        "prior_levels": {"vah": levels[0], "val": levels[1], "vpoc": levels[2]},
        "window_ms": WINDOW_MS,
        "max_chunk_ms": MAX_CHUNK_MS,
        "window_count": len(windows),
        "row_count": row_count,
        "usable_rows": usable_rows,
        "usable_fraction": usable_rows / row_count if row_count else 0.0,
        "wall_time_s": wall_seconds,
        "rows_per_second": row_count / wall_seconds if wall_seconds > 0 else 0.0,
        "peak_rss_bytes": peak_rss,
        "peak_rss_gib": peak_rss / 1024**3,
        "parquet_bytes": parquet_bytes,
        "parquet_path": str(parquet_path),
        "columns": list(COLUMNS),
    }
    (out / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def cli_main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="l2_zone_bench.py",
        description="Bounded read-only one-day benchmark of causal L2 window features. "
                    "Outputs only under the setup_lab l2_zone_trigger_bench directory.",
        epilog="Exit codes: 0 benchmark written, 2 invalid inputs/IO, 3 resource abort.")
    parser.add_argument(
        "--l2-root", required=True, type=Path,
        help="Read-only historical root containing btcusdt/depth_l2_raw "
             "(or the depth_l2_raw directory itself).")
    parser.add_argument(
        "--data-dir", type=Path, default=Path("data"),
        help="Read-only data root containing btcusdt/klines_1m/YYYY-MM-DD.parquet.")
    parser.add_argument(
        "--extra-klines-dir", type=Path,
        help="Optional daily 1m klines directory filling missing primary slots.")
    parser.add_argument(
        "--day", default="2026-10-05",
        help="UTC day YYYY-MM-DD to benchmark (default 2026-10-05).")
    parser.add_argument(
        "--out", type=Path,
        help=f"New output directory under {DEFAULT_OUT_BASE}.")
    parser.add_argument("--min-free-ram-gb", type=float, default=15.0)
    parser.add_argument("--max-rss-gb", type=float, default=5.0)
    parser.add_argument("--max-seconds", type=float, default=2400.0)
    parser.add_argument("--low-priority", action="store_true")
    args = parser.parse_args(argv)
    try:
        parsed_day = date.fromisoformat(args.day)
        if parsed_day.isoformat() != args.day:
            raise ValueError("--day must use YYYY-MM-DD")
        for name in ("min_free_ram_gb", "max_rss_gb", "max_seconds"):
            value = getattr(args, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"invalid --{name.replace('_', '-')}")
        out = args.out if args.out is not None else DEFAULT_OUT_BASE / args.day
        summary = run_benchmark(
            args.l2_root, args.data_dir, args.extra_klines_dir, parsed_day, out,
            min_free_ram_gb=args.min_free_ram_gb, max_rss_gb=args.max_rss_gb,
            max_seconds=args.max_seconds, low_priority=args.low_priority)
        print(f"windows={summary['window_count']} rows={summary['row_count']} "
              f"usable_fraction={summary['usable_fraction']:.4f} "
              f"wall_s={summary['wall_time_s']:.2f} "
              f"rows_per_s={summary['rows_per_second']:.1f} "
              f"peak_rss_gib={summary['peak_rss_gib']:.3f} "
              f"parquet_bytes={summary['parquet_bytes']} out={out}")
        return 0
    except (InsufficientMemory, MemoryError) as exc:
        print(f"l2_zone_bench: {exc}", file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(f"l2_zone_bench: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(cli_main())
