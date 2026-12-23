"""Generator ConditionDraft must keep rejecting indicator-compare fields."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.generator.llm_designer.structured_contract import (
    ConditionDraft,
    StrategyDraftV1,
)


def _base_condition() -> dict:
    return {
        "module": "general",
        "indicator": "ohlcv_close",
        "operator": ">",
        "value": 1.0,
        "description": "legacy condition",
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"value_indicator": "donchian_upper"},
        {"value_timeframe": "1D"},
        {"value_lag_evaluations": 1},
        {"only_at_close": "1D"},
    ],
)
def test_condition_draft_rejects_indicator_compare_fields(extra):
    with pytest.raises(ValidationError):
        ConditionDraft(**_base_condition(), **extra)


def test_condition_draft_rejects_value_indicator_only_condition():
    cond = _base_condition()
    cond.pop("value")
    cond["value_indicator"] = "donchian_upper"
    with pytest.raises(ValidationError):
        ConditionDraft(**cond)


def test_strategy_draft_rejects_indicator_compare_condition_field():
    with pytest.raises(ValidationError):
        StrategyDraftV1(
            name="probe",
            direction="LONG",
            primary_timeframe="5m",
            required_conditions=[
                {**_base_condition(), "value_indicator": "donchian_upper"}
            ],
            optional_min_required=0,
            optional_conditions=[],
            exit_config={
                "stop_loss": {"type": "pct_from_entry", "value": 0.5},
                "tp1_rr": 2.0,
            },
        )


def test_legacy_condition_draft_still_valid():
    cond = ConditionDraft(**_base_condition())
    assert cond.indicator == "ohlcv_close"
    assert cond.value == 1.0
