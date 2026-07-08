"""Unit test: native entry path must propagate the strategy's ExitConfig.

RED test (SDD-1b Task A): confirms the bug where the native branch passes
ExitConfig() defaults instead of the strategy's loaded exit_config to
OpenPosition.from_signal.

This test MUST FAIL before the fix and PASS after the 2-line fix in
yaml_signal_strategy.py (~line 490).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from backend_nautilus.signals.models import ExitConfig, SignalType
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_signal() -> SimpleNamespace:
    """Minimal Signal-like object accepted by OpenPosition.from_signal."""
    return SimpleNamespace(
        type=SignalType.LONG,
        entry_price=50_000.0,
        price=50_000.0,
        stop_loss=49_000.0,
        take_profit=51_000.0,
        take_profit_2=None,
        position_size_pct=100.0,
        strategy_name="test_strat",
        timestamp=1_000,
        convergence_score=3,
    )


def _make_strategy(exit_config: ExitConfig):
    """Minimal Strategy mock with a real ExitConfig."""
    strategy = Mock()
    strategy.exit_config = exit_config
    strategy.enabled = True
    strategy.cooldown_seconds = 0
    strategy.max_daily_trades = 100
    return strategy


def _bare_native_strategy(exit_config: ExitConfig) -> YAMLSignalStrategy:
    """YAMLSignalStrategy in native mode (sim=None) with all path guards stubbed."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._sim = None  # native mode: the ExitConfig bug lives in this branch
    strat._current_position = None
    # JD cleanup: bare __new__ harness never runs __init__, so the position
    # gate's `self._pending_native_exit is not None` read in `_evaluate`
    # (yaml_signal_strategy.py) has no attribute to read. Pre-existing/unrelated
    # to the ExitConfig propagation this file tests — trivial init-only fix, no
    # product code touched.
    strat._pending_native_exit = None
    strat._strategies = {"test_strat": _make_strategy(exit_config)}
    strat._last_signal_time = {}
    strat._daily_count = {}
    strat.signals = []

    # Stub guards so _evaluate reaches the entry branch at line 490
    strat._get_current_price = Mock(return_value=50_000.0)
    strat._context = Mock()
    strat._context.is_valid.return_value = True
    strat._context.is_stale.return_value = False
    strat._check_cooldown = Mock(return_value=True)
    strat._check_daily_limit = Mock(return_value=True)

    # A3 naked-SL guard reads evaluation.stop_loss_price on entry — a real
    # non-HOLD EvaluationResult always carries a computed stop, so the mock must too.
    evaluation = SimpleNamespace(signal="LONG", stop_loss_price=49_000.0)
    strat._trigger_evaluator = Mock()
    strat._trigger_evaluator.evaluate_strategy.return_value = evaluation

    strat._create_signal = Mock(return_value=_make_signal())
    strat._submit_native_entry = Mock()
    return strat


# ── Tests ──────────────────────────────────────────────────────────────────────

def test_native_entry_propagates_strategy_tp1_close_pct():
    """Native path must use strategy.exit_config.tp1_close_pct=100, not default 50.

    Before the fix: ExitConfig() default gives tp1_close_pct=50.0 → FAILS here.
    After the fix:  _load_exit_config(strategy) gives tp1_close_pct=100.0 → PASSES.
    """
    strategy_exit_config = ExitConfig(
        tp1_close_pct=100.0,
        exit_on_context_invalidation=False,
        max_hold_seconds=1800,
    )

    strat = _bare_native_strategy(strategy_exit_config)
    strat._evaluate(now_ms=1_000.0)

    assert strat._current_position is not None, (
        "No position opened — signal gate failed before reaching entry branch"
    )
    assert strat._current_position.exit_config is not None, (
        "exit_config is None on the opened position"
    )
    assert strat._current_position.exit_config.tp1_close_pct == 100.0, (
        f"Expected tp1_close_pct=100.0 (strategy YAML value) but got "
        f"{strat._current_position.exit_config.tp1_close_pct}. "
        f"ExitConfig() default=50.0 is the known bug."
    )


def test_native_entry_propagates_context_invalidation_flag():
    """Native path must not override exit_on_context_invalidation with True (default)."""
    strategy_exit_config = ExitConfig(
        tp1_close_pct=100.0,
        exit_on_context_invalidation=False,  # strategy says False; default is True
        max_hold_seconds=1800,
    )

    strat = _bare_native_strategy(strategy_exit_config)
    strat._evaluate(now_ms=1_000.0)

    assert strat._current_position is not None
    assert strat._current_position.exit_config.exit_on_context_invalidation is False, (
        "exit_on_context_invalidation should be False (from strategy), "
        "not True (ExitConfig() default). Same root cause as tp1_close_pct bug."
    )


def test_native_entry_propagates_max_hold_seconds():
    """Native path must not reset max_hold_seconds to 0 (default)."""
    strategy_exit_config = ExitConfig(
        tp1_close_pct=100.0,
        exit_on_context_invalidation=False,
        max_hold_seconds=1800,  # strategy says 1800; default is 0
    )

    strat = _bare_native_strategy(strategy_exit_config)
    strat._evaluate(now_ms=1_000.0)

    assert strat._current_position is not None
    assert strat._current_position.exit_config.max_hold_seconds == 1800, (
        f"Expected max_hold_seconds=1800 (from strategy) but got "
        f"{strat._current_position.exit_config.max_hold_seconds}. "
        f"ExitConfig() default=0 is the known bug."
    )
