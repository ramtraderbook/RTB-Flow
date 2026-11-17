"""Contract-level checks for structured strategy drafts."""
from dataclasses import asdict
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from backend_nautilus.signals.strategy_loader import parse_strategy_dict
from backend_nautilus.signals.strategy_validator import validate_and_normalize_strategy

from backend.generator.llm_designer.structured_contract import (
    StrategyDraftV1,
    draft_to_existing_yaml_dict,
    dump_canonical_yaml,
    existing_yaml_dict_to_draft,
    validate_round_trip,
)


STRATEGY_DIR = Path(__file__).resolve().parents[2] / "signals" / "strategies"
PRODUCTION_YAMLS = sorted(STRATEGY_DIR.glob("*.yaml"))
UNSUPPORTED_PRODUCTION_YAMLS = {}


def _normalized_executable(data):
    strategy = parse_strategy_dict(data)
    validate_and_normalize_strategy(strategy, data)
    result = asdict(strategy)
    # Identity and descriptive metadata are not executable; size is run-owned.
    for key in ("name", "description", "version", "tags", "position_size"):
        result.pop(key)
    return result


def test_production_fixture_set():
    assert len(PRODUCTION_YAMLS) == 31
    rejected = set()
    for path in PRODUCTION_YAMLS:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        try:
            existing_yaml_dict_to_draft(data)
        except ValidationError:
            rejected.add(path.name)
    assert rejected == set(UNSUPPORTED_PRODUCTION_YAMLS)
    assert all(UNSUPPORTED_PRODUCTION_YAMLS.values())


@pytest.mark.parametrize("path", PRODUCTION_YAMLS, ids=lambda p: p.name)
def test_production_yaml_equivalence(path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    expected = _normalized_executable(data)
    if path.name in UNSUPPORTED_PRODUCTION_YAMLS:
        with pytest.raises(ValidationError):
            existing_yaml_dict_to_draft(data)
        return
    draft = existing_yaml_dict_to_draft(data)
    compiled = yaml.safe_load(dump_canonical_yaml(draft_to_existing_yaml_dict(draft)))
    assert _normalized_executable(compiled) == expected


@pytest.fixture
def draft_data():
    return {
        "name": "synthetic_long", "direction": "LONG", "primary_timeframe": "5m",
        "required_conditions": [{"module": "general", "indicator": "price_above_vwap_session",
                                 "operator": "==", "value": True, "description": "test"}],
        "optional_min_required": 0, "optional_conditions": [],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}, "tp1_rr": 2.0},
    }


def test_compile_and_round_trip(draft_data):
    draft = StrategyDraftV1(**draft_data)
    compiled = draft_to_existing_yaml_dict(draft)
    assert "position_size" not in compiled
    assert dump_canonical_yaml(compiled) == dump_canonical_yaml(draft_to_existing_yaml_dict(draft))
    assert validate_round_trip(compiled) == compiled


@pytest.mark.parametrize("operator,value", [("between", 1), (">", [1, 2]), (">", "1"), (">", True), (">", float("nan")), ("<", float("inf"))])
def test_reject_invalid_conditions(draft_data, operator, value):
    draft_data["required_conditions"][0].update(operator=operator, value=value)
    with pytest.raises(ValidationError):
        StrategyDraftV1(**draft_data)


def test_reject_unknown_fields(draft_data):
    draft_data["exit_config"]["unexpected"] = 1
    with pytest.raises(ValidationError):
        StrategyDraftV1(**draft_data)


@pytest.mark.parametrize("exit_config", [
    {"trailing": {"activation_rr": -1.0}},
    {"max_hold_seconds": -5},
    {"tp1_close_pct": 101.0},
])
def test_reject_invalid_exit_values(draft_data, exit_config):
    draft_data["exit_config"].update(exit_config)
    with pytest.raises(ValidationError):
        StrategyDraftV1(**draft_data)


def test_omitted_enabled_keeps_loader_default(draft_data):
    compiled = draft_to_existing_yaml_dict(StrategyDraftV1(**draft_data))
    assert compiled["enabled"] is True
    compiled.pop("enabled")
    converted = draft_to_existing_yaml_dict(existing_yaml_dict_to_draft(compiled))
    assert _normalized_executable(compiled) == _normalized_executable(converted)


@pytest.mark.parametrize("minimum,conditions", [(0, True), (1, True), (1, False)])
def test_absent_optional_gate_rejects_content(draft_data, minimum, conditions):
    draft_data.update(optional_present=False, optional_min_required=minimum,
                      optional_conditions=draft_data["required_conditions"] if conditions else [])
    with pytest.raises(ValidationError):
        StrategyDraftV1(**draft_data)


def test_existing_yaml_conversion(draft_data):
    original = draft_to_existing_yaml_dict(StrategyDraftV1(**draft_data))
    original["position_size"] = {"sizing_mode": "fixed_usd", "fixed_usd_amount": 100}
    converted = draft_to_existing_yaml_dict(existing_yaml_dict_to_draft(original))
    assert "position_size" not in converted
    assert converted == {key: value for key, value in original.items() if key != "position_size"}


@pytest.mark.parametrize("kind", ["fixed_pct", "pct_from_entry", "pct", "percentage", "atr_multiple", "below_indicator", "none"])
def test_stop_variants(draft_data, kind):
    draft_data["exit_config"]["stop_loss"] = {"type": kind, "value": 0.5}
    draft = StrategyDraftV1(**draft_data)
    assert draft_to_existing_yaml_dict(draft)["exit_config"]["stop_loss"]["type"] == kind
