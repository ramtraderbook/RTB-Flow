#!/usr/bin/env python3
"""Convert daily aggTrades parquet files to Nautilus ParquetDataCatalog.

Pre-converts BTCUSDT-PERP.BINANCE TradeTick + 5m/15m/1h/4h/1D Bar data so
run_backtest_nautilus.py --use-catalog can skip pandas->Nautilus conversion.

Usage:
    python scripts/convert_aggTrades_to_catalog.py \
        --from 2026-01-01 --to 2026-03-31

    python scripts/convert_aggTrades_to_catalog.py \
        --from 2026-01-01 --to 2026-03-31 --force --workers 4

Incremental: skips days already converted (marker files in
<catalog-dir>/_rtb_markers/). Use --force to re-convert.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ── Path setup ─────────────────────────────────────────────────────────────────
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"

for _p in [NAUTILUS_ROOT, PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, NAUTILUS_ROOT)
sys.path.insert(0, PROJECT_ROOT)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert aggTrades parquet -> Nautilus ParquetDataCatalog",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--from", dest="date_from", required=True,
        help="Start date YYYY-MM-DD (inclusive).",
    )
    parser.add_argument(
        "--to", dest="date_to", required=True,
        help="End date YYYY-MM-DD (inclusive).",
    )
    parser.add_argument(
        "--symbol", default="btcusdt",
        help="Symbol in lowercase. Default: btcusdt.",
    )
    parser.add_argument(
        "--data-dir", default=os.path.join(PROJECT_ROOT, "data"),
        help="Historical data directory. Default: <project_root>/data.",
    )
    parser.add_argument(
        "--catalog-dir",
        default=os.path.join(PROJECT_ROOT, "data", "nautilus_catalog", "btcusdt"),
        help="Catalog output directory. Default: data/nautilus_catalog/btcusdt/.",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Re-convert days even if marker files exist.",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Verbose logging.",
    )
    return parser.parse_args()


def _marker_path(catalog_dir: str, day_str: str) -> str:
    return os.path.join(catalog_dir, "_rtb_markers", f"{day_str}.json")


def _parquet_signature(parquet_path: Path) -> dict[str, str | int]:
    """Return a stable signature for source parquet used by marker validation."""
    stat = parquet_path.stat()
    return {
        "path": str(parquet_path),
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
    }


def _build_marker_payload(*, day: str, symbol: str, parquet_path: Path) -> dict[str, object]:
    return {
        "schema": 1,
        "day": day,
        "symbol": symbol.lower(),
        "source": _parquet_signature(parquet_path),
    }


def _marker_matches(*, marker: dict[str, object], expected: dict[str, object]) -> bool:
    return (
        marker.get("schema") == expected.get("schema")
        and marker.get("day") == expected.get("day")
        and marker.get("symbol") == expected.get("symbol")
        and marker.get("source") == expected.get("source")
    )


def _read_marker(catalog_dir: str, day_str: str) -> dict[str, object] | None:
    path = Path(_marker_path(catalog_dir, day_str))
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _is_converted(catalog_dir: str, day_str: str) -> bool:
    return os.path.exists(_marker_path(catalog_dir, day_str))


def _mark_converted(catalog_dir: str, day_str: str, payload: dict[str, object]) -> None:
    mp = _marker_path(catalog_dir, day_str)
    os.makedirs(os.path.dirname(mp), exist_ok=True)
    Path(mp).write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def _date_range(date_from: str, date_to: str) -> list[str]:
    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    days = []
    while dt <= dt_end:
        days.append(dt.strftime("%Y-%m-%d"))
        dt += timedelta(days=1)
    return days


def _should_skip_day(*, catalog_dir: str, day_str: str, symbol: str, parquet_path: Path, force: bool) -> bool:
    """True when this day is already converted and source parquet is unchanged."""
    if force or not parquet_path.exists() or not _is_converted(catalog_dir, day_str):
        return False
    marker = _read_marker(catalog_dir, day_str)
    if marker is None:
        return False
    expected = _build_marker_payload(day=day_str, symbol=symbol, parquet_path=parquet_path)
    return _marker_matches(marker=marker, expected=expected)


def main() -> None:
    args = parse_args()

    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    try:
        import pandas as pd
        from nautilus_trader.persistence.catalog import ParquetDataCatalog
        from backend_nautilus.data.catalog_helpers import (
            make_instrument,
            trade_ticks_from_df,
            bars_from_df,
        )
    except ImportError as exc:
        print(f"Error: cannot import required modules: {exc}")
        print(
            "Run with Nautilus venv:\n"
            "  C:/Users/ramir/Desktop/RTB-Flow-nautilus/"
            ".venv-nautilus/Scripts/python.exe scripts/convert_aggTrades_to_catalog.py ..."
        )
        sys.exit(1)

    instrument = make_instrument()
    catalog = ParquetDataCatalog(args.catalog_dir)
    data_dir = Path(args.data_dir)
    days = _date_range(args.date_from, args.date_to)

    # ── Filter already-converted days (unless --force) ─────────────────────────
    to_convert: list[str] = []
    skipped: list[str] = []
    for d in days:
        parquet_path = data_dir / args.symbol / "aggTrades" / f"{d}.parquet"
        if _should_skip_day(
            catalog_dir=args.catalog_dir,
            day_str=d,
            symbol=args.symbol,
            parquet_path=parquet_path,
            force=args.force,
        ):
            skipped.append(d)
        else:
            to_convert.append(d)

    if skipped:
        print(f"Skipping {len(skipped)} already-converted day(s). Use --force to re-convert.")

    if not to_convert:
        print("Nothing to convert.")
        return

    print(f"Converting {len(to_convert)} day(s): {to_convert[0]} -> {to_convert[-1]}")
    print(f"Catalog: {args.catalog_dir}")
    print()

    total_ticks = 0
    total_bars = 0
    t0 = time.monotonic()

    for idx, day_str in enumerate(to_convert):
        parquet_path = data_dir / args.symbol / "aggTrades" / f"{day_str}.parquet"
        if not parquet_path.exists():
            print(f"[SKIP] {day_str} — parquet not found: {parquet_path}")
            continue

        print(f"[{idx+1}/{len(to_convert)}] {day_str} ...", end=" ", flush=True)

        try:
            df = pd.read_parquet(str(parquet_path))
            df = df.sort_values("timestamp").reset_index(drop=True)
        except Exception as exc:
            print(f"ERROR reading parquet: {exc}")
            continue

        try:
            ticks = trade_ticks_from_df(df, instrument)
            bars = bars_from_df(df, instrument)
        except Exception as exc:
            print(f"ERROR converting: {exc}")
            continue

        try:
            catalog.write_data(ticks)
            catalog.write_data(bars)
        except Exception as exc:
            print(f"ERROR writing catalog: {exc}")
            continue

        marker_payload = _build_marker_payload(day=day_str, symbol=args.symbol, parquet_path=parquet_path)
        _mark_converted(args.catalog_dir, day_str, marker_payload)

        n_t = len(ticks)
        n_b = len(bars)
        total_ticks += n_t
        total_bars += n_b
        print(f"{n_t:>8,} ticks, {n_b:>5,} bars  [OK]")

    elapsed = time.monotonic() - t0
    print()
    print(f"Done. {len(to_convert)} day(s) in {elapsed:.1f}s")
    print(f"Total: {total_ticks:,} ticks, {total_bars:,} bars")
    print(f"Catalog: {args.catalog_dir}")


if __name__ == "__main__":
    main()
