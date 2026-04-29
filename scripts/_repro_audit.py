"""Reproduce el audit con la misma signature exacta."""
import asyncio
import os
import sys
import logging

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.backtest.config import BacktestConfig
from backend.backtest.replay import BacktestReplay


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logging.getLogger("signals.strategy_loader").setLevel(logging.DEBUG)
    logging.getLogger("backtest.replay").setLevel(logging.DEBUG)

    single_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_tmp_repro")
    config = BacktestConfig(
        strategy_file=single_dir,
        strategy_name=None,
        date_from="2026-01-15",
        date_to="2026-02-15",
        mode="fast",
        initial_capital=500.0,
        leverage=5,
        symbol="btcusdt",
        data_dir="data",
        output_dir=single_dir,
        slippage_pct=0.01,
        save_trades=True,
        verbose=False,
        force_enabled=True,
    )
    replay = BacktestReplay()
    result = await replay.run(config, single_dir, db=None)
    print("RESULT KEYS:", list(result.keys()))
    print("REPORT_DIR:", result.get("report_dir"))
    metrics = result.get("metrics")
    if metrics:
        print("TRADES:", metrics.total_trades if hasattr(metrics, 'total_trades') else metrics)
        if hasattr(metrics, 'profit_factor'):
            print("PF:", metrics.profit_factor)


if __name__ == "__main__":
    asyncio.run(main())
