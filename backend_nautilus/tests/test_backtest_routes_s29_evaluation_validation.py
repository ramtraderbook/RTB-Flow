"""S29 — raw-text evaluation duplicate/merge checks shared with the loader.

The API preflight, the manual Generator entrypoint and Campaign intake accept
raw YAML text; they must reject the same `evaluation` duplicates/merges the
file loader rejects, before the YAML is accepted or a run is launched.
"""
from __future__ import annotations

import hashlib

import pytest
import yaml

from backend_nautilus.signals.strategy_loader import load_loaded_strategy
from backend_nautilus.signals.strategy_validator import StrategyValidationError


def _base_yaml(name: str = "eval_validation_probe") -> str:
    data = {
        "name": name,
        "version": "2.0",
        "description": "S29 probe",
        "direction": "LONG",
        "required_conditions": [{
            "module": "general",
            "indicator": "price_high_daily_breakout",
            "operator": "==",
            "value": True,
            "description": "gate",
        }],
        "exit_config": {
            "stop_loss": {"type": "fixed_pct", "value": 0.5},
            "tp1_close_pct": 100,
        },
        "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 100},
    }
    return yaml.safe_dump(data, sort_keys=False)


_DUPLICATE_CASES = [
    "evaluation:\n  mode: bar_close\n  mode: bar_close\n",
    "evaluation: {mode: interval, interval_seconds: 5, interval_seconds: 5}\n",
    "evaluation: {<<: {mode: on_change}}\n",
    "evaluation:\n  mode: bar_close\nevaluation:\n  mode: on_change\n",
    "evaluation: {mode: bar_close}\nbase: &b {evaluation: {mode: on_change}}\n<<: *b\n",
]


@pytest.mark.parametrize("suffix", _DUPLICATE_CASES)
def test_api_validate_yaml_rejects_duplicate_or_merge_evaluation(suffix):
    from backend_nautilus.api.backtest_routes import _validate_yaml_content_static

    raw = _base_yaml() + suffix
    result = _validate_yaml_content_static(raw)
    assert result["valid"] is False, result
    assert any(
        "evaluation" in err and ("duplic" in err or "merge" in err)
        for err in result["errors"]
    ), result["errors"]


def test_api_validate_yaml_accepts_valid_on_change():
    from backend_nautilus.api.backtest_routes import _validate_yaml_content_static

    result = _validate_yaml_content_static(_base_yaml() + "evaluation: {mode: on_change}\n")
    assert result["valid"] is True, result


@pytest.mark.parametrize("suffix", _DUPLICATE_CASES)
def test_generator_manual_validation_rejects_duplicate_or_merge_evaluation(suffix):
    from fastapi import HTTPException
    from backend.api.generator_routes import _validate_manual_yaml_or_raise

    with pytest.raises(HTTPException) as excinfo:
        _validate_manual_yaml_or_raise(_base_yaml() + suffix)
    assert excinfo.value.status_code == 400
    assert "evaluation" in str(excinfo.value.detail).lower()


@pytest.mark.parametrize("suffix", _DUPLICATE_CASES)
def test_loader_and_campaign_reject_the_same_raw_text(tmp_path, suffix):
    raw = _base_yaml() + suffix
    path = tmp_path / "eval_validation_probe.yaml"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(StrategyValidationError):
        load_loaded_strategy(str(path))

    from backend_nautilus.campaign.library import validate_strategy_version

    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    with pytest.raises(ValueError):
        validate_strategy_version("s29_strategy", raw.encode("utf-8"), digest)


_MANUAL_VALID_YAML = """name: "valid_manual_strategy"
direction: "LONG"
required_conditions:
  - module: "general"
    indicator: "price_high_daily_breakout"
    operator: "=="
    value: true
    description: "Breakout diario"
optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "aggressive_burst_detected"
      operator: "=="
      value: true
      description: "Burst agresivo catalogado"
exit_config:
  stop_loss:
    type: "fixed_pct"
    value: 0.5
"""


@pytest.mark.parametrize("suffix", [
    "evaluation: {mode: typo}\n",
    "evaluation: {mode: interval}\n",
    "evaluation: {mode: interval, interval_seconds: 7}\n",
    "evaluation: {mode: on_change, interval_seconds: 5}\n",
    "evaluation: {mode: bar_close, interval_seconds: 5}\n",
    "evaluation: []\n",
    "evaluation: {mode: bar_close, bogus: 1}\n",
])
def test_generator_manual_validation_rejects_invalid_evaluation_like_loader(
    tmp_path, suffix,
):
    from fastapi import HTTPException
    from backend.api.generator_routes import _validate_manual_yaml_or_raise

    raw = _base_yaml() + suffix
    path = tmp_path / "invalid_evaluation_probe.yaml"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(StrategyValidationError) as loader_excinfo:
        load_loaded_strategy(str(path))

    with pytest.raises(HTTPException) as excinfo:
        _validate_manual_yaml_or_raise(raw)
    assert excinfo.value.status_code == 400
    assert str(excinfo.value.detail) == str(loader_excinfo.value)


def test_generator_manual_validation_accepts_yaml_without_evaluation():
    from backend.api.generator_routes import _validate_manual_yaml_or_raise

    parsed = _validate_manual_yaml_or_raise(_MANUAL_VALID_YAML)
    assert parsed["name"] == "valid_manual_strategy"
    assert "evaluation" not in parsed


@pytest.mark.parametrize("suffix,mode", [
    ("evaluation: {mode: interval, interval_seconds: 5}\n", "interval"),
    ("evaluation: {mode: on_change}\n", "on_change"),
])
def test_generator_manual_validation_rejects_intrabar_before_cribado(suffix, mode):
    from fastapi import HTTPException
    from backend.api.generator_routes import _validate_manual_yaml_or_raise

    with pytest.raises(HTTPException) as excinfo:
        _validate_manual_yaml_or_raise(_MANUAL_VALID_YAML + suffix)
    assert excinfo.value.status_code == 400
    detail = str(excinfo.value.detail)
    assert mode in detail
    assert "fresh Replay Nautilus" in detail
