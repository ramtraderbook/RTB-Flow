#!/usr/bin/env python3
"""Regenerate the committed Nautilus CI fidelity fixture dataset."""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = PROJECT_ROOT / "data"
DEFAULT_OUTPUT = PROJECT_ROOT / "backend_nautilus" / "tests" / "fixtures" / "data"
DEFAULT_SYMBOL = "btcusdt"
DEFAULT_DAY = "2026-03-10"
DEFAULT_KLINES_DAY = "2026-03-09"
MAX_TOTAL_BYTES = 1_000_000


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Regenerate tiny real-market CI fixtures")
    parser.add_argument("--source", default=str(DEFAULT_SOURCE), help="Source data root")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Output fixture data root")
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL, help="Symbol directory, default btcusdt")
    parser.add_argument("--day", default=DEFAULT_DAY, help="aggTrades/OI day to copy")
    parser.add_argument(
        "--klines-day",
        default=DEFAULT_KLINES_DAY,
        help="1m klines seed day to copy, default previous session day",
    )
    parser.add_argument("--agg-rows", type=int, default=50_000, help="aggTrades rows to keep")
    parser.add_argument("--compression", default="zstd", help="Parquet compression")
    return parser.parse_args()


def _require_columns(df: pd.DataFrame, expected: list[str], path: Path) -> None:
    actual = list(df.columns)
    if actual != expected:
        raise AssertionError(f"Unexpected columns in {path}: {actual}")


def _write_parquet(df: pd.DataFrame, path: Path, compression: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False, compression=compression)


def regenerate(
    source: Path,
    output: Path,
    symbol: str,
    day: str,
    klines_day: str,
    agg_rows: int,
    compression: str,
) -> dict[str, int]:
    symbol = symbol.lower()
    src_symbol = source / symbol
    out_symbol = output / symbol
    if out_symbol.exists():
        shutil.rmtree(out_symbol)

    agg_src = src_symbol / "aggTrades" / f"{day}.parquet"
    oi_src = src_symbol / "oi_history" / f"{day}.parquet"
    klines_src = src_symbol / "klines_1m" / f"{klines_day}.parquet"

    agg = pd.read_parquet(agg_src).head(agg_rows)
    oi = pd.read_parquet(oi_src)
    klines = pd.read_parquet(klines_src)

    _require_columns(
        agg,
        ["agg_trade_id", "price", "quantity", "first_trade_id", "last_trade_id", "timestamp", "is_buyer_maker"],
        agg_src,
    )
    _require_columns(oi, ["timestamp", "sum_open_interest", "sum_open_interest_value"], oi_src)
    _require_columns(
        klines,
        [
            "open_time",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "close_time",
            "quote_volume",
            "trades",
            "taker_buy_volume",
            "taker_buy_quote_volume",
        ],
        klines_src,
    )

    if len(agg) != agg_rows:
        raise AssertionError(f"aggTrades row count mismatch: {len(agg)} != {agg_rows}")
    if len(oi) <= 0:
        raise AssertionError("OI fixture must have at least one row")
    if len(klines) != 1440:
        raise AssertionError(f"klines_1m row count mismatch: {len(klines)} != 1440")

    _write_parquet(agg, out_symbol / "aggTrades" / f"{day}.parquet", compression)
    _write_parquet(oi, out_symbol / "oi_history" / f"{day}.parquet", compression)
    _write_parquet(klines, out_symbol / "klines_1m" / f"{klines_day}.parquet", compression)

    total_size = sum(path.stat().st_size for path in out_symbol.rglob("*.parquet"))
    if total_size >= MAX_TOTAL_BYTES:
        raise AssertionError(f"Fixture size too large: {total_size} >= {MAX_TOTAL_BYTES}")

    return {
        "aggTrades_rows": len(agg),
        "oi_history_rows": len(oi),
        "klines_1m_rows": len(klines),
        "total_bytes": total_size,
    }


def main() -> int:
    args = _parse_args()
    stats = regenerate(
        source=Path(args.source),
        output=Path(args.output),
        symbol=args.symbol,
        day=args.day,
        klines_day=args.klines_day,
        agg_rows=args.agg_rows,
        compression=args.compression,
    )
    print(
        "Regenerated CI fixtures: "
        f"aggTrades={stats['aggTrades_rows']}, "
        f"oi_history={stats['oi_history_rows']}, "
        f"klines_1m={stats['klines_1m_rows']}, "
        f"total_bytes={stats['total_bytes']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
