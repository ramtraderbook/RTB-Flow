"""Tests de `wfo/yaml_variant.py` — round-trip a traves del REAL strategy_loader.

Acceptance-blocking (design's Risks table, "Temp-YAML silent-default"): el
round-trip DEBE pasar por `backend_nautilus.signals.strategy_loader.load_strategies`
real, nunca un stub, para garantizar que el override sobrevive y no cae a un
default del schema.
"""

from __future__ import annotations

import copy

import yaml

from backend_nautilus.analysis.wfo.yaml_variant import write_variant
from backend_nautilus.signals.strategy_loader import load_strategies


def _base_dict() -> dict:
    return {
        "name": "test_variant_strategy",
        "version": "2.0",
        "description": "test",
        "direction": "LONG",
        "enabled": True,
        "required_conditions": [
            {"module": "orderflow", "indicator": "delta", "operator": ">", "value": 100, "description": "d"},
        ],
        "optional_conditions": {
            "min_required": 1,
            "conditions": [
                {"module": "depth", "indicator": "sat", "operator": ">", "value": 40, "description": "d"},
            ],
        },
        "stop_loss": {"type": "below_indicator", "value": 0.5, "offset_pct": 0.1},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "take_profit_2": {"type": "rr_ratio", "value": 3.0},
        "position_size": {"sizing_mode": "convergence", "base_pct": 5.0, "per_extra_optional": 2.0, "max_pct": 10.0},
        "exit_config": {
            "trailing": {"enabled": True, "pct": 0.3, "activation_rr": 1.0, "offset_pct": 0.05},
            "tp1_close_pct": 50,
            "max_hold_seconds": 1800,
        },
    }


def test_round_trip_overridden_value_survives_real_loader(tmp_path):
    base = _base_dict()
    params = {"stop_loss.value": 1.8}
    variant_dir = str(tmp_path / "variant")

    path = write_variant(base, params, variant_dir, strategy_basename="test_variant_strategy")
    assert path == str(tmp_path / "variant" / "test_variant_strategy.yaml")

    strategies = load_strategies(variant_dir)
    assert "test_variant_strategy" in strategies
    loaded = strategies["test_variant_strategy"]
    assert loaded.stop_loss.value == 1.8
    assert loaded.stop_loss.value != base["stop_loss"]["value"]


def test_unrelated_fields_preserved_unchanged(tmp_path):
    base = _base_dict()
    params = {"stop_loss.value": 2.2, "exit_config.trailing.pct": 0.75}
    variant_dir = str(tmp_path / "variant2")
    write_variant(base, params, variant_dir, strategy_basename="test_variant_strategy")

    strategies = load_strategies(variant_dir)
    loaded = strategies["test_variant_strategy"]

    assert loaded.stop_loss.value == 2.2
    assert loaded.exit_config.trailing_pct == 0.75

    # Everything else matches base
    assert loaded.take_profit.value == base["take_profit"]["value"]
    assert loaded.take_profit_2.value == base["take_profit_2"]["value"]
    assert loaded.required_conditions[0].value == base["required_conditions"][0]["value"]
    assert loaded.optional_conditions.min_required == base["optional_conditions"]["min_required"]
    assert loaded.exit_config.trailing_activation_rr == base["exit_config"]["trailing"]["activation_rr"]
    assert loaded.exit_config.max_hold_seconds == base["exit_config"]["max_hold_seconds"]


def test_two_writes_same_params_byte_identical(tmp_path):
    base = _base_dict()
    params = {"stop_loss.value": 1.5, "take_profit.value": 2.5}

    dir_a = str(tmp_path / "a")
    dir_b = str(tmp_path / "b")
    path_a = write_variant(copy.deepcopy(base), params, dir_a, strategy_basename="test_variant_strategy")
    path_b = write_variant(copy.deepcopy(base), params, dir_b, strategy_basename="test_variant_strategy")

    with open(path_a, "r", encoding="utf-8") as fh:
        content_a = fh.read()
    with open(path_b, "r", encoding="utf-8") as fh:
        content_b = fh.read()
    assert content_a == content_b


def test_array_index_and_nested_dict_paths_both_settable(tmp_path):
    base = _base_dict()
    params = {
        "required_conditions[0].value": 250,
        "exit_config.trailing.pct": 0.9,
    }
    variant_dir = str(tmp_path / "variant3")
    write_variant(base, params, variant_dir, strategy_basename="test_variant_strategy")

    with open(f"{variant_dir}/test_variant_strategy.yaml", "r", encoding="utf-8") as fh:
        written = yaml.safe_load(fh)

    assert written["required_conditions"][0]["value"] == 250
    assert written["exit_config"]["trailing"]["pct"] == 0.9
