"""Contract-level checks for structured strategy drafts."""
import pytest
from pydantic import ValidationError

from backend.generator.llm_designer.structured_contract import (
    StrategyDraftV1,
    draft_to_existing_yaml_dict,
    dump_canonical_yaml,
    existing_yaml_dict_to_draft,
    validate_round_trip,
)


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


def test_reject_loader_normalization(draft_data):
    draft_data["exit_config"]["trailing"] = {"activation_rr": -1.0}
    compiled = draft_to_existing_yaml_dict(StrategyDraftV1(**draft_data))
    with pytest.raises(ValueError, match="normaliz"):
        validate_round_trip(compiled)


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
