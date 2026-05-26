"""
04_dummy_backtest.py
---------------------
Runs a Nautilus BacktestEngine with a no-op Strategy over one day of BTCUSDT-PERP
TradeTick data. Measures throughput and verifies the full pipeline end-to-end.

The DummyStrategy:
  - Subscribes to trade ticks for BTCUSDT-PERP.BINANCE
  - Counts ticks received
  - Produces no signals, no orders

Usage:
  python poc/04_dummy_backtest.py [--date YYYY-MM-DD] [--from-catalog]
"""

import argparse
import time
from decimal import Decimal
from pathlib import Path

from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.config import BacktestEngineConfig, StrategyConfig, LoggingConfig
from nautilus_trader.model.currencies import USDT, BTC
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import CryptoPerpetual
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.persistence.catalog import ParquetDataCatalog
from nautilus_trader.trading.strategy import Strategy


CATALOG_PATH = r"C:\Users\ramir\Desktop\RTB-Flow-nautilus\poc\catalog"
INSTRUMENT_ID = InstrumentId(Symbol("BTCUSDT-PERP"), Venue("BINANCE"))


# ── Strategy ──────────────────────────────────────────────────────────────────

class DummyStrategyConfig(StrategyConfig, frozen=True):
    instrument_id: str = "BTCUSDT-PERP.BINANCE"


class DummyStrategy(Strategy):
    """
    No-op strategy: subscribes to trade ticks and counts them.
    Does not generate any signals or orders.
    """

    def __init__(self, config: DummyStrategyConfig):
        super().__init__(config)
        self.tick_count = 0
        self._instrument_id = InstrumentId.from_str(config.instrument_id)

    def on_start(self):
        instrument = self.cache.instrument(self._instrument_id)
        if instrument is None:
            self.log.error(f"Instrument {self._instrument_id} not found in cache")
            return
        self.subscribe_trade_ticks(self._instrument_id)
        self.log.info(f"DummyStrategy started — subscribed to {self._instrument_id}")

    def on_trade_tick(self, tick: TradeTick):
        self.tick_count += 1

    def on_stop(self):
        self.log.info(f"DummyStrategy stopped — processed {self.tick_count:,} ticks")


# ── Backtest setup ─────────────────────────────────────────────────────────────

def build_instrument() -> CryptoPerpetual:
    """Build a minimal BTCUSDT-PERP instrument definition."""
    now_ns = int(time.time() * 1e9)
    return CryptoPerpetual(
        instrument_id=INSTRUMENT_ID,
        raw_symbol=Symbol("BTCUSDT"),
        base_currency=BTC,
        quote_currency=USDT,
        settlement_currency=USDT,
        is_inverse=False,
        price_precision=1,
        size_precision=3,
        price_increment=Price.from_str("0.1"),
        size_increment=Quantity.from_str("0.001"),
        ts_event=now_ns,
        ts_init=now_ns,
        maker_fee=Decimal("0.0002"),
        taker_fee=Decimal("0.0005"),
    )


def load_ticks_from_catalog(date: str) -> list[TradeTick]:
    """Load TradeTick data from the Nautilus catalog for a given date."""
    catalog = ParquetDataCatalog(CATALOG_PATH)
    ticks = catalog.trade_ticks(
        instrument_ids=[str(INSTRUMENT_ID)],
    )
    return ticks


def run_backtest(date: str) -> dict:
    t0 = time.perf_counter()

    # 1. Load ticks
    ticks = load_ticks_from_catalog(date)
    t_load = time.perf_counter()

    if not ticks:
        raise RuntimeError(f"No ticks found in catalog. Run 03_load_catalog.py --date {date} first.")

    print(f"  Loaded {len(ticks):,} ticks from catalog in {t_load - t0:.2f}s")

    # 2. Configure engine (minimal logging to avoid noise)
    engine_config = BacktestEngineConfig(
        logging=LoggingConfig(log_level="ERROR"),
    )
    engine = BacktestEngine(config=engine_config)

    # 3. Add venue
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        starting_balances=[Money(100_000, USDT)],
    )

    # 4. Add instrument
    instrument = build_instrument()
    engine.add_instrument(instrument)

    # 5. Add data
    engine.add_data(ticks)
    t_setup = time.perf_counter()
    print(f"  Engine setup in {t_setup - t_load:.2f}s")

    # 6. Add strategy
    strategy_config = DummyStrategyConfig(instrument_id=str(INSTRUMENT_ID))
    strategy = DummyStrategy(config=strategy_config)
    engine.add_strategy(strategy)

    # 7. Run
    t_run_start = time.perf_counter()
    engine.run()
    t_run_end = time.perf_counter()

    wall_time = t_run_end - t_run_start
    tick_count = strategy.tick_count
    throughput = tick_count / wall_time if wall_time > 0 else 0

    return {
        "tick_count": tick_count,
        "wall_time_s": wall_time,
        "throughput_tps": throughput,
        "t_load_s": t_load - t0,
        "t_setup_s": t_setup - t_load,
        "t_total_s": t_run_end - t0,
    }


def main():
    parser = argparse.ArgumentParser(description="Dummy Nautilus backtest — BTCUSDT-PERP TradeTick")
    parser.add_argument("--date", default="2026-01-10")
    args = parser.parse_args()

    print(f"\nRunning dummy backtest for {args.date}...")
    print(f"Instrument: {INSTRUMENT_ID}")

    stats = run_backtest(args.date)

    print(f"\n{'='*50}")
    print(f"BACKTEST RESULTS")
    print(f"{'='*50}")
    print(f"  Ticks processed : {stats['tick_count']:,}")
    print(f"  Wall time       : {stats['wall_time_s']:.3f}s")
    print(f"  Throughput      : {stats['throughput_tps']:,.0f} ticks/s")
    print(f"  Load time       : {stats['t_load_s']:.2f}s")
    print(f"  Setup time      : {stats['t_setup_s']:.2f}s")
    print(f"  Total wall time : {stats['t_total_s']:.2f}s")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()
