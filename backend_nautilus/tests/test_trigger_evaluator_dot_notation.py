"""Regression test for TriggerEvaluator dot-notation subfield extraction.

Judgment Day Ronda 2 (MEDIUM finding): when a condition uses dot-notation
(e.g. ``oi_divergence.signal``) but the registry publishes a SCALAR (not a
dict) under that key, the old code fell through the "extract subfield" guard
and compared the raw scalar against ``condition.value`` directly — a false
positive. A condition that requires a subfield must never be satisfied by a
bare scalar.
"""
from __future__ import annotations

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.models import SignalCondition
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator


def _make_evaluator() -> tuple[TriggerEvaluator, RegistryAdapter]:
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise")
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    return te, adapter


def test_dot_notation_scalar_value_is_not_met():
    te, adapter = _make_evaluator()
    # Registry publishes a bare scalar (not a dict) under "oi_divergence".
    adapter.set("oi_divergence", "bullish")

    condition = SignalCondition(
        module="general",
        indicator="oi_divergence.signal",
        operator="==",
        value="bullish",
        description="dot-notation subfield on a scalar value",
    )

    assert te._evaluate_condition(condition) is False


def test_dot_notation_dict_subfield_still_works():
    te, adapter = _make_evaluator()
    # Registry publishes a dict — the existing subfield-extraction path must
    # remain green.
    adapter.set("oi_divergence", {"signal": "bullish", "strength": 0.8})

    condition = SignalCondition(
        module="general",
        indicator="oi_divergence.signal",
        operator="==",
        value="bullish",
        description="dot-notation subfield on a dict value",
    )

    assert te._evaluate_condition(condition) is True


def test_dot_notation_dict_missing_subfield_is_not_met():
    te, adapter = _make_evaluator()
    adapter.set("oi_divergence", {"strength": 0.8})

    condition = SignalCondition(
        module="general",
        indicator="oi_divergence.signal",
        operator="==",
        value="bullish",
        description="dot-notation subfield absent from dict",
    )

    assert te._evaluate_condition(condition) is False
