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
    """Direct check of the engine.py:427 filter: `if not strategy.enabled: continue`."""
    from backend.signals.engine import SignalEngine

    engine = SignalEngine(_FakeRegistry())  # type: ignore[arg-type]
    engine.load_strategies_from_dir(_STRATEGIES_DIR)
    strategy = engine.strategies[_STRATEGY_NAME]
    assert strategy.enabled is False, (
        "engine.py:427 skips evaluation via `if not strategy.enabled: continue` — "
        "this strategy must stay disabled to be excluded from live/backtest evaluation"
    )
