"""A-LOW2 — backtest↔live parity for conditions on an INACTIVE module.

A condition referencing a module that is not active for this backtest mode
(e.g. `depth` in "precise") used to raise BacktestInvalidStrategyError for BOTH
required AND optional conditions, aborting the whole backtest. In LIVE the same
condition just returns False. That broke parity for an OPTIONAL condition
(backtest aborted, live continued).

Fix: the required/optional distinction is honored via `is_required`:
  - REQUIRED on an inactive module → keeps the fail-loud abort.
  - OPTIONAL on an inactive module → returns False in backtest (matching live).
"""
from __future__ import annotations

import pytest

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.models import (
    BacktestInvalidStrategyError,
    OptionalConditionsConfig,
    SignalCondition,
    StopLossConfig,
    Strategy,
)
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator


def _make_evaluator() -> tuple[TriggerEvaluator, RegistryAdapter]:
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise")  # depth inactive
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    return te, adapter


_DEPTH_COND = SignalCondition(
    module="depth",  # inactive in precise
    indicator="dom_imbalance",
    operator=">",
    value=0.5,
    description="depth condition on an inactive module",
)


# ── Unit level: _evaluate_condition honors is_required ──────────────────────────

def test_required_inactive_module_still_aborts():
    """REQUIRED condition on an inactive module keeps the fail-loud abort."""
    te, _ = _make_evaluator()
    with pytest.raises(BacktestInvalidStrategyError):
        te._evaluate_condition(_DEPTH_COND, now_ms=0.0, is_required=True)


def test_optional_inactive_module_returns_false_in_backtest():
    """OPTIONAL condition on an inactive module → False in backtest (matches live)."""
    te, _ = _make_evaluator()
    assert te._evaluate_condition(_DEPTH_COND, now_ms=0.0, is_required=False) is False


def test_default_is_required_true_preserves_abort():
    """Default is_required=True preserves the original abort for existing callers
    (exit_conditions eval, tests)."""
    te, _ = _make_evaluator()
    with pytest.raises(BacktestInvalidStrategyError):
        te._evaluate_condition(_DEPTH_COND, now_ms=0.0)


# ── Integration: evaluate_strategy ──────────────────────────────────────────────

def _valid_context(now_ms: float) -> ContextState:
    ctx = ContextState()
    ctx.evaluated_at = now_ms
    ctx.valid_until = now_ms + 4 * 3600 * 1000
    ctx.market_mode = "TRENDING_BULLISH"
    ctx.compute_permissions(
        ["TRENDING_BULLISH", "TRENDING_BEARISH", "RANGE", "TRANSITION"],
        ["TRENDING_BULLISH", "TRENDING_BEARISH", "RANGE", "TRANSITION"],
    )
    return ctx


def _strategy(*, optional_depth: bool, required_depth: bool) -> Strategy:
    required = [
        SignalCondition(
            module="general",
            indicator="ohlcv_close",
            operator=">",
            value=0.0,  # satisfiable once ohlcv_close is set
            description="price positive",
        )
    ]
    if required_depth:
        required.append(_DEPTH_COND)

    optional = None
    if optional_depth:
        optional = OptionalConditionsConfig(min_required=0, conditions=[_DEPTH_COND])

    return Strategy(
        name="a_low2_strat",
        version="2.0",
        description="",
        direction="LONG",
        required_conditions=required,
        optional_conditions=optional,
        stop_loss=StopLossConfig(type="fixed_pct", value=0.5),
    )


def test_optional_depth_condition_does_not_abort_backtest():
    """A strategy with an OPTIONAL depth condition evaluates (optional counts as
    False), producing a signal instead of aborting — parity with live."""
    te, adapter = _make_evaluator()
    now_ms = 1_700_000_000_000.0
    adapter.set("ohlcv_close", 100_000.0)  # general module, price + required cond

    strategy = _strategy(optional_depth=True, required_depth=False)
    ctx = _valid_context(now_ms)

    # Must NOT raise; min_required=0 so the optional (False) still passes the gate.
    result = te.evaluate_strategy(strategy, ctx, now_ms)
    assert result.signal == "LONG", f"expected LONG (optional depth just counts False), got {result.signal}"
    assert result.optional_passed == 0


def test_required_depth_condition_aborts_backtest():
    """A strategy with a REQUIRED depth condition still aborts (fail-loud)."""
    te, adapter = _make_evaluator()
    now_ms = 1_700_000_000_000.0
    adapter.set("ohlcv_close", 100_000.0)

    strategy = _strategy(optional_depth=False, required_depth=True)
    ctx = _valid_context(now_ms)

    with pytest.raises(BacktestInvalidStrategyError):
        te.evaluate_strategy(strategy, ctx, now_ms)
