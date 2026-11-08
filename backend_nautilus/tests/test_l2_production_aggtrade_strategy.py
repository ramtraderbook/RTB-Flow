"""Production aggTrade strategy admission; no fixture bytes are authority."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest


_ROOT = Path(__file__).parents[2]
_PRODUCTION = _ROOT / "backend" / "signals" / "strategies" / "l2_aggtrade_rsi_sensitivity_long.yaml"


def test_production_strategy_is_admitted_by_bounded_aggtrade_bar_policy():
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.l2_manifest import validate_production_strategy_source
    from backend_nautilus.signals.strategy_loader import load_loaded_strategy

    path = validate_production_strategy_source(_PRODUCTION)
    loaded = load_loaded_strategy(str(path))
    assert loaded.file_stem == "l2_aggtrade_rsi_sensitivity_long"
    assert loaded.yaml_name == "l2_aggtrade_rsi_sensitivity_long"
    assert loaded.macro_entry_gate_enabled is False
    assert hashlib.sha256(path.read_bytes()).hexdigest() == loaded.sha256
    # The existing strict bound-composition policy selects only replay-produced bars.
    from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
    plan = plan_for_strategies(loaded.strategies.values(), mode="precise", planner_mode=PlannerMode.STRICT, include_context=False)
    assert plan.actors == ["OHLCVActor", "TechnicalIndicatorsActor"]
    assert build_raw_actors_and_strategy is not None


@pytest.mark.parametrize("path", [
    _ROOT / "backend_nautilus" / "tests" / "fixtures" / "strategies" / "l2_aggtrade_rsi_long.yaml",
    _ROOT / "backend_nautilus" / "tests" / "test_l2_production_aggtrade_strategy.py",
])
def test_production_source_policy_rejects_fixture_and_test_paths(path):
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_production_strategy_source

    with pytest.raises(ManifestError, match="production strategy source"):
        validate_production_strategy_source(path)


@pytest.mark.skipif(
    os.environ.get("RTB_RUN_OPERATOR_INPUT_TESTS") != "1",
    reason="operator-owned inputs not verified; opt in explicitly with RTB_RUN_OPERATOR_INPUT_TESTS=1",
)
def test_operator_authority_binds_complete_immutable_execution_identity():
    _OPERATOR_ROOT = Path(os.environ["LOCALAPPDATA"]) / "RTB-Flow" / "l2-operator-inputs" / "wu4c-production-aggtrade-strategy-v3"
    _AUTHORITY = _OPERATOR_ROOT.parent / "wu4c-production-aggtrade-strategy-v3.input-authority.json"
    from backend_nautilus.backtest.l2_manifest import validate_operator_input_authority

    assert _OPERATOR_ROOT.is_dir()
    authority = validate_operator_input_authority(
        _AUTHORITY, project_id="rtb", capture_authority_sha256="7dcf8d79cc82c32dfb81675806b71910199e051de95b096e123d9c47757071d1",
    )
    assert authority["strategy_path"].read_bytes() == _PRODUCTION.read_bytes()
    assert authority["execution_identity"]["instrument_id"] == "BTCUSDT-PERP.BINANCE"
    assert authority["capture_authority_sha256"] == "7dcf8d79cc82c32dfb81675806b71910199e051de95b096e123d9c47757071d1"
    assert authority["capture_receipt_sha256"] == "5e5576706bfe5ac4d34d759a2322b7890eb03203f714b700bf9b615d2d5fe326"
    assert authority["derivation"]["bar_types"] == [
        "BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL",
        "BTCUSDT-PERP.BINANCE-15-MINUTE-LAST-EXTERNAL",
        "BTCUSDT-PERP.BINANCE-1-HOUR-LAST-EXTERNAL",
        "BTCUSDT-PERP.BINANCE-4-HOUR-LAST-EXTERNAL",
        "BTCUSDT-PERP.BINANCE-1-DAY-LAST-EXTERNAL",
    ]
    assert authority["scope"] == {
        "result_class": "EXPERIMENTAL", "backtest_only": True,
        "sensitivity_only": True, "promotion_allowed": False,
    }
