"""Regression: stop_loss/take_profit type "percentage" is an alias of "fixed_pct".

Canonical (Nautilus) engine mirror of backend/tests/test_sl_percentage_alias.py.
Before this fix a YAML using type: "percentage" silently produced SL=None
(the position ran with no stop). "percentage" must behave exactly like
"fixed_pct" for both stop-loss and take-profit, and unknown types must still
return None (fail-closed, unchanged). Parity between the two engines matters.
"""
from __future__ import annotations

from types import SimpleNamespace

from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator


def _cfg(type_: str, value: float) -> SimpleNamespace:
    return SimpleNamespace(
        type=type_, value=value, module=None, indicator=None, offset_pct=0.0
    )


def _ev() -> TriggerEvaluator:
    return TriggerEvaluator(registry=SimpleNamespace())


def test_percentage_alias_stop_loss_matches_fixed_pct():
    ev = _ev()
    for direction in ("LONG", "SHORT"):
        pct = ev._calculate_stop_loss(_cfg("percentage", 1.0), 100.0, direction)
        fixed = ev._calculate_stop_loss(_cfg("fixed_pct", 1.0), 100.0, direction)
        assert pct is not None
        assert pct == fixed
    assert ev._calculate_stop_loss(_cfg("percentage", 1.0), 100.0, "LONG") == 99.0
    assert ev._calculate_stop_loss(_cfg("percentage", 1.0), 100.0, "SHORT") == 101.0


def test_percentage_alias_take_profit_matches_fixed_pct():
    ev = _ev()
    for direction in ("LONG", "SHORT"):
        pct = ev._calculate_take_profit(_cfg("percentage", 2.0), 100.0, None, direction)
        fixed = ev._calculate_take_profit(_cfg("fixed_pct", 2.0), 100.0, None, direction)
        assert pct is not None
        assert pct == fixed


def test_unknown_sl_type_still_returns_none():
    ev = _ev()
    assert ev._calculate_stop_loss(_cfg("bogus_type", 1.0), 100.0, "LONG") is None
