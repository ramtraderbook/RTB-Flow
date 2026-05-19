#!/usr/bin/env python3
"""cProfile sobre replay_strategy_from_cache para encontrar el siguiente
bottleneck del cache replay loop.

Uso:
    python scripts/profile_cache_replay.py
"""
import asyncio
import cProfile
import pstats
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.backtest.config import BacktestConfig
from backend.backtest.indicator_cache import replay_strategy_from_cache


CACHE_DIR = "data/indicator_cache/btcusdt_precise"
STRATEGY_YAML = "backend/signals/strategies/05142026_test_generator_manual_vah_position_only.yaml"
DATE_FROM = "2025-10-01"
DATE_TO = "2026-04-10"
PROFILE_OUT = "logs/cache_replay.prof"


def _make_config() -> BacktestConfig:
    return BacktestConfig(
        strategy_file="backend/signals/strategies",
        strategy_name="05142026_test_generator_manual_vah_position_only",
        date_from=DATE_FROM, date_to=DATE_TO,
        mode="precise",
        initial_capital=500.0, leverage=5,
        slippage_pct=0.01,
        symbol="btcusdt", data_dir="data", output_dir="results",
        save_trades=False, verbose=False, force_enabled=False,
        entry_fee_type="taker", exit_fee_type="taker",
        taker_fee=0.00055, maker_fee=0.00020,
        max_position_size_pct=100.0, allow_shorts=True,
        timeframes=["5m", "15m", "1h", "4h", "1D"],
        indicator_update_interval=5, max_trades=0,
    )


async def run_once():
    config = _make_config()
    result = await replay_strategy_from_cache(
        cache_path=CACHE_DIR,
        strategy_yaml_path=STRATEGY_YAML,
        config=config,
        date_from=DATE_FROM, date_to=DATE_TO,
    )
    m = result["metrics"]
    print(f"\nFinal: cap={m['final_capital']:.2f} pnl={m['total_pnl']:.2f} "
          f"trades={m['total_trades']} pf={m['profit_factor']:.2f} "
          f"wr={m['win_rate']:.1f}%")


def main():
    print(f"cProfile: replay_strategy_from_cache {DATE_FROM} -> {DATE_TO}")
    print(f"  Cache:    {CACHE_DIR}")
    print(f"  Strategy: {STRATEGY_YAML}")
    print(f"  Output:   {PROFILE_OUT}")
    print()

    prof = cProfile.Profile()
    prof.enable()
    asyncio.run(run_once())
    prof.disable()

    Path(PROFILE_OUT).parent.mkdir(parents=True, exist_ok=True)
    prof.dump_stats(PROFILE_OUT)

    print(f"\n=== TOP 25 by tottime ===")
    p = pstats.Stats(PROFILE_OUT).strip_dirs()
    p.sort_stats("tottime").print_stats(25)

    print(f"\n=== TOP 20 by cumtime ===")
    p.sort_stats("cumtime").print_stats(20)


if __name__ == "__main__":
    main()
