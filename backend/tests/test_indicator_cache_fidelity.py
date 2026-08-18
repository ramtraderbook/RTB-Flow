"""Validación bit-exact: replay desde cache vs full replay.

Este test es el guardian de la fidelity del IndicatorStreamCache.
Si falla, alguien rompió la equivalencia entre los dos paths de
evaluación de strategy.

Estrategia del test
===================
1. Correr el full replay de una strategy → capturar metrics + cache.
2. Correr la misma strategy desde el cache → capturar metrics.
3. Comparar trade-por-trade (mismos timestamps, mismos precios, mismo PnL).

Si las dos paths producen los mismos trades en los mismos momentos al
mismo precio, el cache es bit-exact equivalente al replay full. Es la
única garantía aceptable: cualquier desviación significa que el cache
está mintiendo y los resultados de strategies evaluadas masivamente
con cache son humo.

Nota: este test corre un backtest real (1 día precise). Tarda ~2 min.
Marcado con `@pytest.mark.slow` para skip en runs rapidos si hace falta.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

# Legacy backtest imports Settings at module load even though this harness never
# contacts Binance. Keep the offline fidelity test self-contained.
os.environ.setdefault("BINANCE_API_KEY", "test_dummy_key")
os.environ.setdefault("BINANCE_API_SECRET", "test_dummy_secret")

_DATA_DATE = "2026-01-01"


def _require_precise_test_data(project_root: Path) -> Path:
    """Resolve the optional external replay fixture or skip when unavailable."""
    from backend.backtest.data_loader import DataLoader

    data_dir = Path(os.environ.get("RTB_TEST_DATA_DIR", project_root / "data"))
    availability = DataLoader(str(data_dir)).check_data_availability(
        _DATA_DATE, _DATA_DATE, "precise", "btcusdt"
    )
    if availability["available_count"] == 0:
        pytest.skip(
            f"External precise replay data unavailable for {_DATA_DATE}; "
            "install the local dataset to run this slow fidelity harness."
        )
    return data_dir


@pytest.mark.slow
@pytest.mark.asyncio
async def test_cache_replay_bit_exact_vs_full_replay():
    """Full replay + cache replay deben dar mismos trades bit-exact."""
    from backend.backtest.config import BacktestConfig
    from backend.backtest.replay import BacktestReplay
    from backend.backtest.indicator_cache import CacheBuilder, replay_strategy_from_cache

    project_root = Path(__file__).resolve().parents[2]
    test_data_dir = _require_precise_test_data(project_root)
    strategies_dir = project_root / "backend" / "signals" / "strategies"

    # Strategy mínima para test rápido: solo la diagnóstica que NO usa indicadores depth
    strategy_name = "05142026_test_generator_manual_vah_position_only"
    strategy_yaml = strategies_dir / f"{strategy_name}.yaml"
    if not strategy_yaml.exists():
        pytest.skip(f"Strategy YAML not found: {strategy_yaml}")

    # Aislar el strategy en un dir temporal para que load_strategies_from_dir
    # solo cargue esta — evita interferencia de otras strategies del dir real.
    with tempfile.TemporaryDirectory(prefix="rtb_cache_test_") as tmp_dir:
        tmp_strat_dir = Path(tmp_dir) / "strategies"
        tmp_strat_dir.mkdir()
        shutil.copy(strategy_yaml, tmp_strat_dir / strategy_yaml.name)
        cache_path = Path(tmp_dir) / "cache.pkl.gz"

        config = BacktestConfig(
            strategy_file=str(tmp_strat_dir),
            strategy_name=strategy_name,
            date_from=_DATA_DATE,
            date_to=_DATA_DATE,
            mode="precise",
            initial_capital=500.0, leverage=5,
            slippage_pct=0.01,
            symbol="btcusdt",
            data_dir=str(test_data_dir),
            output_dir=str(Path(tmp_dir) / "results"),
            save_trades=False, verbose=False, force_enabled=False,
            entry_fee_type="taker", exit_fee_type="taker",
            taker_fee=0.00055, maker_fee=0.00020,
            max_position_size_pct=100.0, allow_shorts=True,
            timeframes=["5m", "15m", "1h", "4h", "1D"],
            indicator_update_interval=5, max_trades=0,
        )

        # 1. Full replay + build cache
        replay = BacktestReplay()
        cache_builder = CacheBuilder(
            output_path=cache_path,
            metadata={
                "date_from": config.date_from,
                "date_to": config.date_to,
                "symbol": config.symbol,
                "mode": config.mode,
                "built_by_test": True,
            },
        )
        full_result = await replay.run(
            config, str(tmp_strat_dir), db=None, cache_builder=cache_builder,
        )
        cache_builder.finalize()
        assert cache_path.exists(), "Cache file not created"

        # 2. Cache replay del mismo strategy
        cache_result = await replay_strategy_from_cache(
            cache_path=cache_path,
            strategy_yaml_path=tmp_strat_dir,  # dir → carga todos (= solo el 1)
            config=config,
        )

        # 3. Comparación bit-exact
        m_full = full_result["metrics"]
        m_cache = cache_result["metrics"]
        assert m_full["total_trades"] == m_cache["total_trades"], (
            f"trade_count mismatch: full={m_full['total_trades']} cache={m_cache['total_trades']}"
        )
        assert abs(m_full["final_capital"] - m_cache["final_capital"]) < 1e-6, (
            f"capital mismatch: full={m_full['final_capital']} cache={m_cache['final_capital']}"
        )
        assert abs(m_full["total_pnl"] - m_cache["total_pnl"]) < 1e-6, (
            f"pnl mismatch: full={m_full['total_pnl']} cache={m_cache['total_pnl']}"
        )

        # Trade-por-trade
        trades_full = full_result["trades"]
        trades_cache = cache_result["trades"]
        assert len(trades_full) == len(trades_cache)

        def _get(t, key):
            """Trades pueden ser dataclass o dict — accesar uniforme."""
            return t[key] if isinstance(t, dict) else getattr(t, key)

        for i, (tf, tc) in enumerate(zip(trades_full, trades_cache)):
            assert _get(tf, "entry_time") == _get(tc, "entry_time"), f"trade {i}: entry_time mismatch"
            assert abs(_get(tf, "entry_price") - _get(tc, "entry_price")) < 1e-6, f"trade {i}: entry_price mismatch"
            assert _get(tf, "exit_time") == _get(tc, "exit_time"), f"trade {i}: exit_time mismatch"
            assert abs(_get(tf, "exit_price") - _get(tc, "exit_price")) < 1e-6, f"trade {i}: exit_price mismatch"
            assert abs(_get(tf, "pnl_net") - _get(tc, "pnl_net")) < 1e-6, f"trade {i}: pnl_net mismatch"
