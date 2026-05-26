"""
03_load_catalog.py
------------------
Loads the converted TradeTick parquet into a Nautilus ParquetDataCatalog.

This script reads the raw converted parquet (from 02_convert_parquet.py),
constructs TradeTick objects, and writes them via the catalog API so Nautilus
can query them using its internal format.

Usage:
  python poc/03_load_catalog.py [--date YYYY-MM-DD]
"""

import argparse
import time
from pathlib import Path

import pyarrow.parquet as pq

from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.persistence.catalog import ParquetDataCatalog


CATALOG_PATH = r"C:\Users\ramir\Desktop\RTB-Flow-nautilus\poc\catalog"
DATA_PATH = r"C:\Users\ramir\Desktop\RTB-Flow-nautilus\poc\data"

INSTRUMENT_ID = InstrumentId(Symbol("BTCUSDT-PERP"), Venue("BINANCE"))

AGGRESSOR_MAP = {
    1: AggressorSide.BUYER,
    2: AggressorSide.SELLER,
}


def load_converted_parquet(date: str) -> list[TradeTick]:
    """
    Read the converted parquet and build TradeTick objects.
    Returns list of TradeTick, sorted by ts_event ascending.
    """
    parquet_path = Path(DATA_PATH) / f"trade_ticks_{date}.parquet"
    if not parquet_path.exists():
        raise FileNotFoundError(
            f"Converted parquet not found: {parquet_path}\n"
            f"Run 02_convert_parquet.py --date {date} first."
        )

    table = pq.read_table(parquet_path)
    df = table.to_pandas()

    # Sort by ts_event — required by Nautilus catalog
    df = df.sort_values("ts_event").reset_index(drop=True)

    ticks = []
    for row in df.itertuples(index=False):
        tick = TradeTick(
            instrument_id=INSTRUMENT_ID,
            price=Price.from_str(row.price),
            size=Quantity.from_str(row.size),
            aggressor_side=AGGRESSOR_MAP[row.aggressor_side],
            trade_id=TradeId(row.trade_id),
            ts_event=row.ts_event,
            ts_init=row.ts_init,
        )
        ticks.append(tick)

    return ticks


def main():
    parser = argparse.ArgumentParser(description="Load TradeTick parquet into Nautilus catalog")
    parser.add_argument("--date", default="2026-01-10")
    args = parser.parse_args()

    print(f"Loading date: {args.date}")

    t0 = time.perf_counter()
    ticks = load_converted_parquet(args.date)
    t_load = time.perf_counter()

    print(f"  Built {len(ticks):,} TradeTick objects in {t_load - t0:.2f}s")

    catalog = ParquetDataCatalog(CATALOG_PATH)

    t_write_start = time.perf_counter()
    catalog.write_data(ticks)
    t_write_end = time.perf_counter()

    print(f"  Written to catalog in {t_write_end - t_write_start:.2f}s")
    print(f"  Catalog path: {CATALOG_PATH}")

    # Verify we can query back
    instrument_id = InstrumentId(Symbol("BTCUSDT-PERP"), Venue("BINANCE"))
    result = catalog.trade_ticks(instrument_ids=[str(instrument_id)])
    print(f"  Catalog query returned: {len(result):,} ticks")
    if result:
        print(f"  First tick: {result[0]}")
        print(f"  Last tick : {result[-1]}")

    print(f"\nTotal wall time: {t_write_end - t0:.2f}s")


if __name__ == "__main__":
    main()
