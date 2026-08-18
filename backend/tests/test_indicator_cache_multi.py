"""Capa 2 fidelity: multi-strategy parallel eval bit-exact a single-strategy eval.

Cada strategy evaluada en paralelo via evaluate_strategies_from_cache debe dar
los MISMOS trades y metrics que evaluarla sola via replay_strategy_from_cache.

Si falla, la implementación de Capa 2 está cross-contaminando state entre
strategies (un bug que invalidaría toda la pipeline de hunt de edge).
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
async def test_multi_strategy_eval_matches_single_strategy_eval():
    """N strategies en paralelo dan mismos resultados que evaluarlas una a una."""
    from backend.backtest.config import BacktestConfig
    from backend.backtest.replay import BacktestReplay
    from backend.backtest.indicator_cache import (
        CacheBuilder,
        replay_strategy_from_cache,
        evaluate_strategies_from_cache,
    )

    project_root = Path(__file__).resolve().parents[2]
    test_data_dir = _require_precise_test_data(project_root)
    strategies_dir = project_root / "backend" / "signals" / "strategies"

    # Dos strategies que usan indicadores disponibles en backtest precise.
    strategy_names = [
        "05142026_test_generator_manual_vah_position_only",
        "05152026_diagnostic_vwap_tap_fidelity",
    ]
    for n in strategy_names:
        if not (strategies_dir / f"{n}.yaml").exists():
            pytest.skip(f"Missing strategy YAML: {n}")

    with tempfile.TemporaryDirectory(prefix="rtb_cache_multi_") as tmp_dir:
        tmp_strat_dir = Path(tmp_dir) / "strategies"
        tmp_strat_dir.mkdir()
        for n in strategy_names:
            shutil.copy(strategies_dir / f"{n}.yaml", tmp_strat_dir / f"{n}.yaml")
        cache_path = Path(tmp_dir) / "cache.pkl.gz"

        config_base = BacktestConfig(
            strategy_file=str(tmp_strat_dir),
            strategy_name=None,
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

        # 1. Build cache una sola vez
        replay = BacktestReplay()
        cache_builder = CacheBuilder(
            output_path=cache_path,
            metadata={
                "date_from": config_base.date_from,
                "date_to": config_base.date_to,
                "symbol": config_base.symbol,
                "mode": config_base.mode,
                "built_by_test": True,
            },
        )
        await replay.run(config_base, str(tmp_strat_dir), db=None, cache_builder=cache_builder)
        cache_builder.finalize()

        # 2. Eval individual de cada strategy (Capa 1)
        single_results = {}
        for n in strategy_names:
            single_results[n] = await replay_strategy_from_cache(
                cache_path=cache_path,
                strategy_yaml_path=tmp_strat_dir / f"{n}.yaml",
                config=config_base,
            )

        # 3. Eval paralela (Capa 2)
        multi_results = await evaluate_strategies_from_cache(
            cache_path=cache_path,
            strategy_yaml_paths=[tmp_strat_dir / f"{n}.yaml" for n in strategy_names],
            config=config_base,
        )

        # 4. Bit-exact por strategy
        def _get(t, key):
            return t[key] if isinstance(t, dict) else getattr(t, key)

        for name in strategy_names:
            s = single_results[name]
            m = multi_results[name]
            assert "error" not in m, f"{name}: Capa 2 failed: {m.get('error')}"

            m_s, m_m = s["metrics"], m["metrics"]
            assert m_s["total_trades"] == m_m["total_trades"], (
                f"{name}: trade_count single={m_s['total_trades']} multi={m_m['total_trades']}"
            )
            assert abs(m_s["final_capital"] - m_m["final_capital"]) < 1e-6, (
                f"{name}: cap single={m_s['final_capital']} multi={m_m['final_capital']}"
            )
            assert abs(m_s["total_pnl"] - m_m["total_pnl"]) < 1e-6, (
                f"{name}: pnl single={m_s['total_pnl']} multi={m_m['total_pnl']}"
            )

            ts_s, ts_m = s["trades"], m["trades"]
            assert len(ts_s) == len(ts_m), f"{name}: len trades mismatch"
            for i, (tf, tc) in enumerate(zip(ts_s, ts_m)):
                assert _get(tf, "entry_time") == _get(tc, "entry_time"), (
                    f"{name}[{i}]: entry_time single={_get(tf, 'entry_time')} multi={_get(tc, 'entry_time')}"
                )
                assert abs(_get(tf, "entry_price") - _get(tc, "entry_price")) < 1e-6
                assert _get(tf, "exit_time") == _get(tc, "exit_time")
                assert abs(_get(tf, "exit_price") - _get(tc, "exit_price")) < 1e-6
                assert abs(_get(tf, "pnl_net") - _get(tc, "pnl_net")) < 1e-6
