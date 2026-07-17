from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_registry_and_actors, build_strategy, run_replay_loop
from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
from backend_nautilus.backtest.nautilus_cache_evaluator import evaluate_from_nautilus_cache
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir


PROJECT_ROOT = Path(str(Path(__file__).resolve().parents[2]))
DATA_DIR = PROJECT_ROOT / "data"
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

# test_cache_vs_fresh_replay_end_to_end_3days_at_1e10 replays a continuous
# 3-day window (2026-03-10..12) and needs real aggTrades for ALL three days.
# The committed CI fixture only carries single/non-consecutive days (03-04,
# 03-10) — genuinely absent real historical data (not a hardcoded-path bug).
# Skip cleanly with an explicit reason instead of failing on a data-free
# checkout; this becomes a real assertion once the 3-day window is cached
# (see CLAUDE.md "Datos descargados").
_3DAY_REQUIRED_FILES = (
    "btcusdt/aggTrades/2026-03-10.parquet",
    "btcusdt/aggTrades/2026-03-11.parquet",
    "btcusdt/aggTrades/2026-03-12.parquet",
)
try:
    _3DAY_DATA_DIR = resolve_data_dir(_3DAY_REQUIRED_FILES)
    _3DAY_DATA_AVAILABLE = True
except FileNotFoundError:
    _3DAY_DATA_DIR = DATA_DIR  # placeholder — never accessed when unavailable
    _3DAY_DATA_AVAILABLE = False
_3DAY_SKIP_REASON = (
    "aggTrades fixture data for 2026-03-10..12 absent — no local data/ and no "
    "committed 3-consecutive-day fixture found"
)


def test_cache_roundtrip_preserves_snapshots_with_strict_tolerance(tmp_path):
    storage = CacheStorage(tmp_path)
    key = CacheKey(
        date="2026-03-10",
        symbol="BTCUSDT",
        code_hash="abcd1234",
        actor_plan_hash="plan001",
        execution_mode="compat_fixed_slippage",
    )

    expected = DayCache(
        key=key,
        snapshots=[
            RegistrySnapshot(timestamp_ms=1, values={"a": 1.0, "b": 2.0}, metadata={}),
            RegistrySnapshot(timestamp_ms=2, values={"a": 1.0 + 1e-12, "b": 3.0}, metadata={}),
        ],
        total_ticks=2,
    )

    storage.save(expected)
    loaded = storage.load(key)

    assert loaded is not None
    assert loaded.key == expected.key
    assert loaded.total_ticks == expected.total_ticks
    assert len(loaded.snapshots) == len(expected.snapshots)
    for got, exp in zip(loaded.snapshots, expected.snapshots):
        assert got.timestamp_ms == exp.timestamp_ms
        assert abs(got.values["a"] - exp.values["a"]) <= 1e-10
        assert abs(got.values["b"] - exp.values["b"]) <= 1e-10


def test_cache_load_rejects_stale_code_hash_and_warns(tmp_path, caplog):
    storage = CacheStorage(tmp_path)
    original_key = CacheKey(
        date="2026-03-10",
        symbol="BTCUSDT",
        code_hash="oldhash",
        actor_plan_hash="plan001",
        execution_mode="compat_fixed_slippage",
    )
    storage.save(DayCache(key=original_key, snapshots=[RegistrySnapshot(timestamp_ms=1, values={}, metadata={})]))

    request_key = CacheKey(
        date="2026-03-10",
        symbol="BTCUSDT",
        code_hash="newhash",
        actor_plan_hash="plan001",
        execution_mode="compat_fixed_slippage",
    )

    with caplog.at_level("WARNING"):
        loaded = storage.load(request_key)

    assert loaded is None
    assert "stale cache" in caplog.text.lower()


def _run_fresh_replay(strategy_name: str, days: list[str], data_dir: Path = DATA_DIR):
    replay_start_ms = int(pd.Timestamp(f"{days[0]}T00:00:00Z").timestamp() * 1000)
    registry, actors_with_bar, actors_tick = build_registry_and_actors(
        data_dir=data_dir,
        replay_start_ms=replay_start_ms,
        instrument_id=INSTRUMENT_ID,
        trader_id=f"CACHE-PARITY-{strategy_name}",
        verbose=False,
    )

    config = BacktestConfig(
        strategy_file=str(STRATEGIES_DIR),
        strategy_name=strategy_name,
        execution_mode="compat_fixed_slippage",
        mode="precise",
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        data_dir=str(data_dir),
    )
    strategy = build_strategy(
        registry=registry,
        instrument_id=INSTRUMENT_ID,
        strategies_dir=str(STRATEGIES_DIR),
        backtest_config=config,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
    )

    dfs = []
    for day in days:
        agg_path = data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet"
        if not agg_path.exists():
            pytest.skip(f"aggTrades not found for {day}: {agg_path}")
        dfs.append(pd.read_parquet(agg_path))

    df_all = pd.concat(dfs, ignore_index=True).sort_values("timestamp").reset_index(drop=True)
    run_replay_loop(
        df_trades=df_all,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
        instrument_id=INSTRUMENT_ID,
        strategy=strategy,
        verbose=False,
    )

    return strategy


def _assert_close(a: float, b: float, label: str) -> None:
    assert abs(float(a) - float(b)) <= 1e-10, f"{label}: {a} != {b}"


@pytest.mark.skipif(not _3DAY_DATA_AVAILABLE, reason=_3DAY_SKIP_REASON)
def test_cache_vs_fresh_replay_end_to_end_3days_at_1e10(tmp_path):
    strategy_name = "05152026_diagnostic_vwap_tap_fidelity"
    days = ["2026-03-10", "2026-03-11", "2026-03-12"]

    cache_dir = tmp_path / "nautilus_cache"
    cached_days, _, _ = build_nautilus_cache(
        date_from=days[0],
        date_to=days[-1],
        symbol="btcusdt",
        data_dir=_3DAY_DATA_DIR,
        cache_dir=cache_dir,
        strategy_name=strategy_name,
        strategies_dir=str(STRATEGIES_DIR),
        chunk_days=3,
        warmup_days=0,
        force=True,
        verbose=False,
    )
    assert cached_days == 3

    fresh_strategy = _run_fresh_replay(strategy_name, days, data_dir=_3DAY_DATA_DIR)
    _, cache_metrics, cached_strategy = evaluate_from_nautilus_cache(
        strategy_name=strategy_name,
        date_from=days[0],
        date_to=days[-1],
        initial_capital=500.0,
        leverage=5,
        fees_pct=0.055,
        slippage_pct=0.01,
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=cache_dir,
        verbose=False,
    )

    assert len(cached_strategy.signals) == len(fresh_strategy.signals)
    for got, exp in zip(cached_strategy.signals, fresh_strategy.signals):
        _assert_close(got.timestamp, exp.timestamp, "signal.timestamp")
        _assert_close(got.price, exp.price, "signal.price")
        assert got.type == exp.type
        assert got.strategy_name == exp.strategy_name

    assert len(cached_strategy._sim.trade_history) == len(fresh_strategy._sim.trade_history)
    for i, (got, exp) in enumerate(zip(cached_strategy._sim.trade_history, fresh_strategy._sim.trade_history)):
        _assert_close(got.entry_time, exp.entry_time, f"trade[{i}].entry_time")
        _assert_close(got.exit_time, exp.exit_time, f"trade[{i}].exit_time")
        _assert_close(got.entry_price, exp.entry_price, f"trade[{i}].entry_price")
        _assert_close(got.exit_price, exp.exit_price, f"trade[{i}].exit_price")
        _assert_close(got.pnl_net, exp.pnl_net, f"trade[{i}].pnl_net")
        assert got.exit_reason == exp.exit_reason
        assert got.direction == exp.direction

    _assert_close(cache_metrics["final_capital"], fresh_strategy._sim.capital, "final_capital")
