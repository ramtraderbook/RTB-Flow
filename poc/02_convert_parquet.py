"""
02_convert_parquet.py
---------------------
Converts RTB-Flow aggTrades parquet files to Nautilus TradeTick parquet format.

Column mapping (aggTrades → TradeTick):
  agg_trade_id   → trade_id (string, prefixed "AGG-")
  price          → price (float64, precision 1 decimal for BTCUSDT)
  quantity       → size (float64, precision 3 decimals for BTC)
  is_buyer_maker → aggressor_side: True → SELLER (maker=buyer means taker=seller)
                                   False → BUYER  (maker=seller means taker=buyer)
  timestamp      → ts_event (milliseconds → nanoseconds * 1_000_000)
  ts_event       → ts_init  (same as ts_event for historical data)

Usage:
  python poc/02_convert_parquet.py [--date YYYY-MM-DD] [--input-dir PATH] [--output-dir PATH]
"""

import argparse
import time
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq


# BTCUSDT-PERP precision config
PRICE_PRECISION = 1   # 1 decimal: e.g. 90603.7
SIZE_PRECISION = 3    # 3 decimals: e.g. 0.087 BTC

# Aggressor mapping: is_buyer_maker=True → seller is aggressor (buyer passively filled)
# is_buyer_maker=False → buyer is aggressor (seller passively filled)
# AggressorSide: BUYER=1, SELLER=2
AGGRESSOR_BUYER = 1
AGGRESSOR_SELLER = 2


def convert_day(input_path: Path, output_path: Path) -> dict:
    """
    Convert one aggTrades parquet file to Nautilus TradeTick parquet.
    Returns stats dict with tick_count and timing info.
    """
    t0 = time.perf_counter()

    # Read source
    table = pq.read_table(input_path)
    df = table.to_pandas()
    tick_count = len(df)

    t_read = time.perf_counter()

    # Build Nautilus TradeTick columns
    instrument_id = ["BTCUSDT-PERP.BINANCE"] * tick_count

    # price as string with fixed precision (Nautilus stores as fixed-point int internally)
    price = df["price"].round(PRICE_PRECISION).astype(str)

    # size as string with fixed precision
    size = df["quantity"].round(SIZE_PRECISION).astype(str)

    # aggressor_side: is_buyer_maker=True → SELLER(2), False → BUYER(1)
    aggressor_side = df["is_buyer_maker"].map({True: AGGRESSOR_SELLER, False: AGGRESSOR_BUYER}).astype("int8")

    # trade_id: must be unique string
    trade_id = "AGG-" + df["agg_trade_id"].astype(str)

    # timestamps: source is milliseconds epoch → convert to nanoseconds
    ts_event = (df["timestamp"] * 1_000_000).astype("int64")
    ts_init = ts_event.copy()  # same for historical data

    # Build output Arrow table with Nautilus schema conventions
    out_table = pa.table({
        "instrument_id": pa.array(instrument_id, type=pa.string()),
        "price": pa.array(price.tolist(), type=pa.string()),
        "size": pa.array(size.tolist(), type=pa.string()),
        "aggressor_side": pa.array(aggressor_side.tolist(), type=pa.int8()),
        "trade_id": pa.array(trade_id.tolist(), type=pa.string()),
        "ts_event": pa.array(ts_event.tolist(), type=pa.int64()),
        "ts_init": pa.array(ts_init.tolist(), type=pa.int64()),
    })

    t_transform = time.perf_counter()

    # Write output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(out_table, output_path, compression="snappy")

    t_write = time.perf_counter()

    return {
        "tick_count": tick_count,
        "t_read_s": t_read - t0,
        "t_transform_s": t_transform - t_read,
        "t_write_s": t_write - t_transform,
        "t_total_s": t_write - t0,
        "input_size_mb": input_path.stat().st_size / 1e6,
        "output_size_mb": output_path.stat().st_size / 1e6,
    }


def main():
    parser = argparse.ArgumentParser(description="Convert aggTrades parquet → Nautilus TradeTick parquet")
    parser.add_argument("--date", default="2026-01-10", help="Date to convert (YYYY-MM-DD)")
    parser.add_argument(
        "--input-dir",
        default=r"C:\Users\ramir\Desktop\RTB-Flow-v1.0\data\btcusdt\aggTrades",
    )
    parser.add_argument(
        "--output-dir",
        default=r"C:\Users\ramir\Desktop\RTB-Flow-nautilus\poc\data",
    )
    args = parser.parse_args()

    input_path = Path(args.input_dir) / f"{args.date}.parquet"
    output_path = Path(args.output_dir) / f"trade_ticks_{args.date}.parquet"

    if not input_path.exists():
        print(f"ERROR: Input file not found: {input_path}")
        return 1

    print(f"Converting {input_path.name} ({input_path.stat().st_size / 1e6:.1f} MB)...")
    stats = convert_day(input_path, output_path)

    print(f"\nDone.")
    print(f"  Ticks converted : {stats['tick_count']:,}")
    print(f"  Input size      : {stats['input_size_mb']:.1f} MB")
    print(f"  Output size     : {stats['output_size_mb']:.1f} MB")
    print(f"  Read time       : {stats['t_read_s']:.2f}s")
    print(f"  Transform time  : {stats['t_transform_s']:.2f}s")
    print(f"  Write time      : {stats['t_write_s']:.2f}s")
    print(f"  Total time      : {stats['t_total_s']:.2f}s")
    print(f"  Output          : {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
