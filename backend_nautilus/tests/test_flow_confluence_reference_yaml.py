"""Semantic validator run against the disabled p3_flow_confluence_reference.yaml.

Confirms the reference strategy (flow_confluence_* used only as
optional/filter context, never the sole trigger) validates clean per the
semantic_validator rules (R01-R08 + RA01) — demonstrates catalog entries
(T4) are discoverable and the reference YAML (T5) is well-formed.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from backend.signals.semantic_validator import (
    Severity,
    load_semantic_catalog,
    validate_strategy_semantics,
)

_STRATEGY_PATH = (
    Path(__file__).resolve().parents[2]
    / "backend" / "signals" / "strategies" / "p3_flow_confluence_reference.yaml"
)


def test_reference_yaml_exists():
    assert _STRATEGY_PATH.exists(), f"Reference YAML not found: {_STRATEGY_PATH}"


def test_reference_yaml_is_disabled():
    with open(_STRATEGY_PATH, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    assert data.get("enabled") is False, "Reference strategy must be disabled (enabled: false)"


def test_reference_yaml_uses_flow_confluence_as_context_not_trigger():
    with open(_STRATEGY_PATH, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    required_indicators = {c.get("indicator") for c in data.get("required_conditions", [])}
    assert not required_indicators & {
        "flow_confluence_long", "flow_confluence_short", "flow_confluence_signal",
    }, "flow_confluence_* must NOT be the sole/any required trigger"

    optional_indicators = {
        c.get("indicator") for c in data.get("optional_conditions", {}).get("conditions", [])
    }
    assert optional_indicators & {"flow_confluence_long", "flow_confluence_signal"}, (
        "Reference YAML should demonstrate flow_confluence_* as optional context"
    )


def test_reference_yaml_validates_clean():
    catalog = load_semantic_catalog()
    with open(_STRATEGY_PATH, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    result = validate_strategy_semantics(data, catalog=catalog)

    errors = [i for i in result.issues if i.severity == Severity.ERROR]
    assert result.is_valid, f"Reference YAML failed semantic validation: {errors}"
