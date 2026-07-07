"""Loader/engine test: `enabled: false` strategies parse but never fire live.

Covers the "cvd_divergence_reversal_long.yaml" reference YAML from the
orderflow-signal-wiring change: it must load successfully (proving R01/R02
pass and the YAML schema is valid) but be excluded from SignalEngine
evaluation because `enabled: false` (engine.py:246, 427 filter on
`strategy.enabled`).
"""
from __future__ import annotations

import os
from typing import Any

from backend.signals.strategy_loader import load_strategies

_STRATEGIES_DIR = os.path.join(
    os.path.dirname(__file__), "..", "signals", "strategies"
)
_STRATEGY_NAME = "cvd_divergence_reversal_long"


class _FakeRegistry:
    """Minimal registry stub: enough surface for SignalEngine() construction."""

    def get(self, module: str, key: str) -> Any:
        return None

    def get_module(self, module: str) -> Any:
        return None

    def set(self, module: str, key: str, value: Any) -> None:
        pass


def test_disabled_reference_yaml_parses_successfully() -> None:
    """The disabled reference YAML must load into a valid Strategy object."""
    strategies = load_strategies(_STRATEGIES_DIR)
    assert _STRATEGY_NAME in strategies, (
        f"{_STRATEGY_NAME}.yaml failed to load — check YAML syntax / schema"
    )
    strategy = strategies[_STRATEGY_NAME]
    assert strategy.enabled is False
    assert strategy.direction == "LONG"
    assert strategy.primary_timeframe == "1h"


def test_disabled_strategy_excluded_from_get_referenced_indicators() -> None:
    """SignalEngine.get_referenced_indicators_by_module (name filter=None) must
    exclude disabled strategies from indicator-gate auditing (engine.py:246)."""
    from backend.signals.engine import SignalEngine

    engine = SignalEngine(_FakeRegistry())  # type: ignore[arg-type]
    engine.load_strategies_from_dir(_STRATEGIES_DIR)
    assert _STRATEGY_NAME in engine.strategies

    refs = engine.get_referenced_indicators_by_module(strategy_names=None)
    all_referenced = {ind for inds in refs.values() for ind in inds}

    # A required-condition indicator unique to the disabled strategy must NOT
    # leak into the referenced-indicators audit when no explicit name filter
    # is provided (default path only audits enabled strategies).
    assert "cvd_divergence_1h" not in all_referenced, (
        "Disabled strategy's indicators must not appear in the default "
        "(enabled-only) referenced-indicators audit"
    )


def test_disabled_strategy_never_evaluated_in_signal_loop() -> None:
    """Drives the real SignalEngine.evaluate() loop and confirms the
    engine.py:427 gate (`if not strategy.enabled: continue`) actually
    suppresses signal emission for the disabled strategy.

    The trigger layer is monkeypatched so that ANY strategy handed to it
    would immediately report `all_conditions_met=True, signal="LONG"` — i.e.
    exactly what would happen if this strategy's required_conditions were
    satisfied. If the enabled-filter regressed (e.g. removed or inverted),
    this test would start seeing a LONG signal for the disabled strategy.

    To prove the harness itself is not hollow, the same setup is re-run with
    `enabled` flipped to True and asserts a signal IS produced in that case.
    """
    import asyncio

    from backend.signals.context_state import ContextState
    from backend.signals.engine import SignalEngine
    from backend.signals.models import EvaluationResult

    class _PricedRegistry(_FakeRegistry):
        """Adds a valid current price so evaluate() doesn't bail out early."""

        def get(self, module: str, key: str) -> Any:
            if module == "general" and key == "ohlcv_close":
                return 100_000.0
            return None

    def _run_evaluate_with(enabled: bool):
        engine = SignalEngine(_PricedRegistry())  # type: ignore[arg-type]
        engine.set_backtest_mode(True, "precise")
        engine.load_strategies_from_dir(_STRATEGIES_DIR)
        strategy = engine.strategies[_STRATEGY_NAME]
        strategy.enabled = enabled
        # Isolate the trigger loop to just this one strategy so other
        # (enabled) reference YAMLs can't grab the position first and mask
        # what we're actually testing — the enabled-filter for this strategy.
        engine.strategies = {_STRATEGY_NAME: strategy}

        # Pre-seed a valid/fresh context so _update_context() (which needs a
        # real indicator registry) is skipped entirely — CAPA 1 in evaluate().
        now_ms = 10_000_000.0
        engine._context = ContextState(
            evaluated_at=now_ms,
            valid_until=now_ms + 3_600_000,
            market_mode="TRENDING_BULLISH",
            long_context_allowed=True,
            short_context_allowed=True,
        )

        # Force CAPA 2 (trigger evaluation) to report "conditions met, emit
        # LONG" regardless of which strategy it's handed — simulates the
        # disabled strategy's required_conditions being fully satisfied.
        def _always_long(strat, context, ts):
            return EvaluationResult(
                strategy_name=strat.name,
                timestamp=ts,
                conditions_total=1,
                conditions_passed=1,
                all_conditions_met=True,
                signal="LONG",
                entry_price=100_000.0,
                stop_loss_price=99_000.0,
                take_profit_price=101_000.0,
                convergence_score=1,
            )

        engine.trigger_evaluator.evaluate_strategy = _always_long  # type: ignore[assignment]

        return asyncio.run(engine.evaluate(timestamp_ms=now_ms))

    disabled_signals = _run_evaluate_with(enabled=False)
    assert not any(s.strategy_name == _STRATEGY_NAME for s in disabled_signals), (
        "engine.py:427 must skip evaluation of disabled strategies via "
        "`if not strategy.enabled: continue` — got a signal despite enabled=False"
    )

    # Sanity check: prove this harness is NOT hollow by confirming that with
    # the exact same setup (same fake trigger layer, same context, same
    # price), flipping enabled=True DOES let the strategy through and emit
    # a signal — i.e. the assertion above is actually exercising the filter.
    enabled_signals = _run_evaluate_with(enabled=True)
    assert any(s.strategy_name == _STRATEGY_NAME for s in enabled_signals), (
        "Harness sanity check failed: flipping enabled=True should let the "
        "strategy through the engine.py:427 filter and produce a signal"
    )
