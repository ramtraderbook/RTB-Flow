"""`indicator_filters.exclude` must be enforced, not silently ignored.

A generated strategy that references an excluded registry key (exact name or
glob pattern) is rejected with a reason, and excluded keys never reach the
prompt catalog.
"""
from __future__ import annotations

import pytest

from backend.generator.llm_designer.key_exclusions import (
    filter_catalog,
    validate_excluded_keys,
)
from backend.generator.models import LLMRunConfig


def _strategy(*conditions, optional=(), exits=()):
    return {
        "required_conditions": list(conditions),
        "optional_conditions": {"min_required": 0, "conditions": list(optional)},
        "exit_conditions": list(exits),
    }


def _cond(indicator, timeframe=None, module="general"):
    c = {"module": module, "indicator": indicator, "operator": "==", "value": 1}
    if timeframe:
        c["timeframe"] = timeframe
    return c


@pytest.mark.parametrize("cond", [
    _cond("value_area_state", "4h"),            # resolved key value_area_state_4h
    _cond("value_area_state_1D"),               # raw key
    _cond("oi_percentile_24h"),
])
def test_glob_and_exact_exclusions_reject_required_conditions(cond):
    errors = validate_excluded_keys(_strategy(cond), ["value_area_state_*", "oi_percentile_24h"])
    assert len(errors) == 1 and "excluded" in errors[0]


def test_optional_and_exit_conditions_are_checked_too():
    s = _strategy(_cond("rsi", "15m", "technical"),
                  optional=[_cond("oi_percentile_week")],
                  exits=[_cond("value_area_state", "1h")])
    errors = validate_excluded_keys(s, ["oi_percentile_*", "value_area_state_*"])
    assert len(errors) == 2


@pytest.mark.parametrize("where", ["top", "exit_config"])
@pytest.mark.parametrize("name", ["stop_loss", "take_profit", "take_profit_2"])
def test_structure_anchored_stops_and_targets_are_checked(where, name):
    level = {"type": "structure", "indicator": "value_area_state_4h"}
    s = _strategy(_cond("rsi", "15m", "technical"))
    if where == "top":
        s[name] = level
    else:
        s["exit_config"] = {name: level}
    errors = validate_excluded_keys(s, ["value_area_state_*"])
    assert len(errors) == 1 and name in errors[0]


def test_dot_notation_uses_the_base_key():
    s = _strategy(_cond("oi_divergence.signal"))
    assert validate_excluded_keys(s, ["oi_divergence"])


def test_unrelated_keys_and_empty_exclusions_pass():
    s = _strategy(_cond("rsi", "15m", "technical"), _cond("delta", "5m", "orderflow"))
    assert validate_excluded_keys(s, ["value_area_state_*"]) == []
    assert validate_excluded_keys(s, []) == []
    assert validate_excluded_keys(s, None) == []


def test_catalog_drops_excluded_entries_only():
    catalog = {"general": [{"name": "value_area_state_4h"}, {"name": "vah_4h"}],
               "orderflow": [{"name": "oi_percentile_24h"}, {"name": "delta_5m"}]}
    out = filter_catalog(catalog, ["value_area_state_*", "oi_percentile_*"])
    assert out == {"general": [{"name": "vah_4h"}], "orderflow": [{"name": "delta_5m"}]}
    assert filter_catalog(catalog, []) == catalog


@pytest.mark.parametrize("bad", ["value_area_state_*", [1], [""], {"a": 1}])
def test_run_config_rejects_malformed_exclusions(bad):
    errors = LLMRunConfig.validate_excludes({"exclude": bad})
    assert errors and "exclude" in errors[0]


def test_run_config_accepts_list_of_patterns():
    assert LLMRunConfig.validate_excludes({"exclude": ["value_area_state_*"]}) == []
    assert LLMRunConfig.validate_excludes({}) == []
