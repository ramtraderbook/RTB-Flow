"""Tests for sweep_direction BUY/SELL → UP/DOWN alias normalization.

Validates TriggerEvaluator._evaluate_condition correctly resolves legacy
BUY/SELL values to canonical UP/DOWN for comparison, and emits one-time
deprecation warnings when YAML strategies reference legacy values.

Spec reference: orderflow-indicator-contracts/spec.md
  - Requirement: sweep_direction Normalization
"""
from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.models import SignalCondition
from backend_nautilus.signals.trigger_evaluator import (
    TriggerEvaluator,
    _SWEEP_ALIAS_WARNED,
)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _clear_alias_warnings():
    """Reset the module-level deprecation warning set between tests."""
    _SWEEP_ALIAS_WARNED.clear()


def _make_evaluator() -> TriggerEvaluator:
    """Build a TriggerEvaluator with empty RegistryAdapter."""
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise")
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    return te


def _make_cond(indicator: str, operator: str, value) -> SignalCondition:
    """Build a SignalCondition for sweep_direction."""
    return SignalCondition(
        module="orderflow",
        indicator=indicator,
        operator=operator,
        value=value,
        description=f"sweep_direction_test",
        timeframe=None,
    )


def _set_registry(te: TriggerEvaluator, key: str, value) -> None:
    """Set a value in the registry adapter backing the evaluator."""
    te.registry._adapter.set(key, value)


# ── Alias resolution tests ───────────────────────────────────────────────────


class TestSweepDirectionAlias:
    """sweep_direction BUY/SELL → UP/DOWN alias normalization."""

    def test_legacy_buy_matches_when_registry_has_buy(self):
        """YAML condition sweep_direction == 'BUY' matches registry value 'BUY'."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "BUY")
        cond = _make_cond("sweep_direction", "==", "BUY")
        # Should match (legacy alias)
        assert te._evaluate_condition(cond) is True

    def test_canonical_up_matches_when_registry_has_buy(self):
        """YAML condition sweep_direction == 'UP' matches registry value 'BUY'."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "BUY")
        cond = _make_cond("sweep_direction", "==", "UP")
        # Should match (BUY normalized to UP)
        assert te._evaluate_condition(cond) is True

    def test_legacy_sell_matches_when_registry_has_sell(self):
        """YAML condition sweep_direction == 'SELL' matches registry value 'SELL'."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "SELL")
        cond = _make_cond("sweep_direction", "==", "SELL")
        assert te._evaluate_condition(cond) is True

    def test_canonical_down_matches_when_registry_has_sell(self):
        """YAML condition sweep_direction == 'DOWN' matches registry value 'SELL'."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "SELL")
        cond = _make_cond("sweep_direction", "==", "DOWN")
        assert te._evaluate_condition(cond) is True

    def test_buy_does_not_match_sell(self):
        """BUY/UP does NOT match when registry has SELL."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "SELL")
        cond = _make_cond("sweep_direction", "==", "BUY")
        assert te._evaluate_condition(cond) is False

    def test_up_does_not_match_sell(self):
        """UP does NOT match when registry has SELL."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "SELL")
        cond = _make_cond("sweep_direction", "==", "UP")
        assert te._evaluate_condition(cond) is False

    def test_none_registry_value_returns_false(self):
        """When registry has None for sweep_direction, condition returns False."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", None)
        cond = _make_cond("sweep_direction", "==", "UP")
        assert te._evaluate_condition(cond) is False

    def test_inequality_legacy_buy_with_registry_sell(self):
        """sweep_direction != 'BUY' is True when registry has 'SELL'."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "SELL")
        cond = _make_cond("sweep_direction", "!=", "BUY")
        assert te._evaluate_condition(cond) is True

    def test_inequality_canonical_up_with_registry_sell(self):
        """sweep_direction != 'UP' is True when registry has 'SELL'."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "SELL")
        cond = _make_cond("sweep_direction", "!=", "UP")
        assert te._evaluate_condition(cond) is True

    def test_non_sweep_indicator_not_affected(self):
        """Other indicators with string values are NOT normalized (regression guard)."""
        te = _make_evaluator()
        _set_registry(te, "cvd_dominant_5m", "BUY")
        cond = _make_cond("cvd_dominant_5m", "==", "BUY")
        assert te._evaluate_condition(cond) is True

    def test_non_sweep_indicator_buy_does_not_match_up(self):
        """cvd_dominant_5m == 'UP' does NOT match when registry has 'BUY' (no normalization)."""
        te = _make_evaluator()
        _set_registry(te, "cvd_dominant_5m", "BUY")
        cond = _make_cond("cvd_dominant_5m", "==", "UP")
        assert te._evaluate_condition(cond) is False


class TestSweepDirectionDeprecationWarning:
    """One-time deprecation warning for legacy BUY/SELL condition values."""

    def test_legacy_buy_condition_emits_warning_once(self, caplog):
        """Using 'BUY' in condition emits one deprecation warning."""
        _clear_alias_warnings()
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "BUY")
        cond = _make_cond("sweep_direction", "==", "BUY")

        caplog.set_level(logging.WARNING)
        # First call: should emit warning
        result1 = te._evaluate_condition(cond)
        assert result1 is True
        # Second call: should NOT emit warning (one-time)
        result2 = te._evaluate_condition(cond)
        assert result2 is True

        # Count deprecation warnings
        deprecation_warnings = [
            r for r in caplog.records
            if r.levelno == logging.WARNING and "sweep_direction" in r.message and "deprecated" in r.message.lower()
        ]
        assert len(deprecation_warnings) == 1, (
            f"Expected exactly 1 deprecation warning, got {len(deprecation_warnings)}. "
            f"All records: {[(r.levelname, r.message[:80]) for r in caplog.records]}"
        )

    def test_legacy_sell_condition_emits_warning_once(self, caplog):
        """Using 'SELL' in condition emits one deprecation warning."""
        _clear_alias_warnings()
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "SELL")
        cond = _make_cond("sweep_direction", "==", "SELL")

        caplog.set_level(logging.WARNING)
        result1 = te._evaluate_condition(cond)
        assert result1 is True
        result2 = te._evaluate_condition(cond)
        assert result2 is True

        deprecation_warnings = [
            r for r in caplog.records
            if r.levelno == logging.WARNING and "sweep_direction" in r.message and "deprecated" in r.message.lower()
        ]
        assert len(deprecation_warnings) == 1

    def test_canonical_up_does_not_emit_warning(self, caplog):
        """Using 'UP' in condition does NOT emit deprecation warning."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "BUY")
        cond = _make_cond("sweep_direction", "==", "UP")

        caplog.set_level(logging.WARNING)
        result = te._evaluate_condition(cond)
        assert result is True

        deprecation_warnings = [
            r for r in caplog.records
            if r.levelno == logging.WARNING and "sweep_direction" in r.message
        ]
        assert len(deprecation_warnings) == 0, (
            f"Expected 0 warnings for canonical UP, got {len(deprecation_warnings)}"
        )

    def test_canonical_down_does_not_emit_warning(self, caplog):
        """Using 'DOWN' in condition does NOT emit deprecation warning."""
        te = _make_evaluator()
        _set_registry(te, "sweep_direction", "SELL")
        cond = _make_cond("sweep_direction", "==", "DOWN")

        caplog.set_level(logging.WARNING)
        result = te._evaluate_condition(cond)
        assert result is True

        deprecation_warnings = [
            r for r in caplog.records
            if r.levelno == logging.WARNING and "sweep_direction" in r.message
        ]
        assert len(deprecation_warnings) == 0
