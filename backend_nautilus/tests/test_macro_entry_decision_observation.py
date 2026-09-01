from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.models import EvaluationResult, MacroEntryDecision, SignalType
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig
from scripts.run_live_nautilus import _PublisherThread


def _hold_strategy(decision: MacroEntryDecision) -> YAMLSignalStrategy:
    strategy = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strategy._current_position = None
    strategy._pending_native_exit = None
    strategy._get_current_price = Mock(return_value=50_000.0)
    strategy._context = Mock()
    strategy._context.is_valid.return_value = True
    strategy._context.is_stale.return_value = False
    strategy._check_cooldown = Mock(return_value=True)
    strategy._check_daily_limit = Mock(return_value=True)
    strategy._strategies = {"macro": SimpleNamespace(enabled=True, cooldown_seconds=0, max_daily_trades=1)}
    strategy._trigger_evaluator = Mock()
    strategy._trigger_evaluator.evaluate_strategy.return_value = SimpleNamespace(
        signal="HOLD", macro_entry_decision=decision
    )
    return strategy


def _native_strategy() -> YAMLSignalStrategy:
    return YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir="backend/signals/strategies", registry=RegistryAdapter(),
        backtest_config=BacktestConfig(strategy_file=""), execution_mode="nautilus_trade_fill",
    ))


def test_evaluation_observation_counts_hold_before_signal_admission() -> None:
    strategy = _hold_strategy(MacroEntryDecision.ENFORCED_BLOCKED)

    strategy._evaluate(1_000.0)

    assert strategy.macro_evaluation_decision_counts == {
        "ENFORCED_ALLOWED": 0,
        "ENFORCED_BLOCKED": 1,
        "BYPASSED": 0,
    }
    assert strategy.last_macro_evaluation_decision is MacroEntryDecision.ENFORCED_BLOCKED
    assert strategy.macro_evaluation_observation() == {
        "macro_evaluation_decision_counts": {
            "ENFORCED_ALLOWED": 0,
            "ENFORCED_BLOCKED": 1,
            "BYPASSED": 0,
        },
        "last_macro_evaluation_decision": "ENFORCED_BLOCKED",
    }
    assert not hasattr(strategy, "signals")


def test_signal_creation_preserves_allowed_evaluation_decision() -> None:
    strategy = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strategy._context = SimpleNamespace(market_mode="RANGE")
    yaml = SimpleNamespace(name="macro", position_size=SimpleNamespace())
    evaluation = EvaluationResult(
        strategy_name="macro", timestamp=1.0, conditions_total=1,
        conditions_passed=1, all_conditions_met=True, signal="LONG",
    )

    signal = strategy._create_signal(yaml, evaluation, 50_000.0, 1.0)

    assert signal.macro_entry_decision is MacroEntryDecision.ENFORCED_ALLOWED


def test_blocked_evaluation_cannot_create_a_signal_even_if_malformed() -> None:
    strategy = _hold_strategy(MacroEntryDecision.ENFORCED_BLOCKED)
    strategy._trigger_evaluator.evaluate_strategy.return_value.signal = "LONG"
    strategy._trigger_evaluator.evaluate_strategy.return_value.stop_loss_price = 49_000.0
    strategy._create_signal = Mock(return_value=SimpleNamespace(type=SignalType.HOLD))
    strategy.signals = []
    strategy._last_signal_time = {}
    strategy._daily_count = {}
    strategy._sim = None

    strategy._evaluate(1_000.0)

    strategy._create_signal.assert_not_called()


def test_native_pending_fill_propagates_typed_allowed_to_export() -> None:
    strategy = _native_strategy()
    strategy._pending_native_entry = {
        "strategy_name": "macro", "macro_entry_decision": MacroEntryDecision.ENFORCED_ALLOWED,
    }
    strategy._native_submitted_client_ids.add("CID-ENTRY")

    strategy.on_order_filled(SimpleNamespace(
        ts_event=1_000, client_order_id="CID-ENTRY", order_id="OID-ENTRY",
        position_id="POS-1", order_side="BUY", last_px=50_000.0, last_qty=0.001,
        commission=0.01,
    ))

    assert strategy.native_trade_history[0]["macro_entry_decision"] is MacroEntryDecision.ENFORCED_ALLOWED
    assert strategy.native_trades_for_metrics()[0]["macro_entry_decision"] is MacroEntryDecision.ENFORCED_ALLOWED


def test_live_snapshot_serializes_allowed_and_legacy_macro_decision() -> None:
    allowed = _PublisherThread._native_trade_to_snapshot(
        {"macro_entry_decision": MacroEntryDecision.ENFORCED_ALLOWED}
    )
    legacy = _PublisherThread._native_trade_to_snapshot({})

    assert allowed["macro_entry_decision"] == "ENFORCED_ALLOWED"
    assert legacy["macro_entry_decision"] is None
    bypassed = _PublisherThread._native_trade_to_snapshot({"macro_entry_decision": MacroEntryDecision.BYPASSED})
    assert bypassed["macro_entry_decision"] == "BYPASSED"


def test_bypassed_evaluation_creates_a_signal() -> None:
    strategy = _hold_strategy(MacroEntryDecision.BYPASSED)
    strategy._trigger_evaluator.evaluate_strategy.return_value.signal = "LONG"
    strategy._trigger_evaluator.evaluate_strategy.return_value.stop_loss_price = 49_000.0
    strategy._create_signal = Mock(return_value=SimpleNamespace(type=SignalType.HOLD))
    strategy.signals = []
    strategy._last_signal_time = {}
    strategy._daily_count = {}
    strategy._sim = None

    strategy._evaluate(1_000.0)

    strategy._create_signal.assert_called_once()


def test_l2_audit_observation_serializes_typed_decisions_in_enum_order() -> None:
    from backend_nautilus.backtest.l2_runner import macro_evaluation_observation_for_audit
    strategy = SimpleNamespace(
        macro_evaluation_decision_counts={"BYPASSED": 0, "ENFORCED_BLOCKED": 2, "ENFORCED_ALLOWED": 3},
        last_macro_evaluation_decision=MacroEntryDecision.ENFORCED_ALLOWED,
    )

    assert macro_evaluation_observation_for_audit(strategy) == {
        "macro_evaluation_decision_counts": {
            "ENFORCED_ALLOWED": 3, "ENFORCED_BLOCKED": 2, "BYPASSED": 0,
        },
        "last_macro_evaluation_decision": "ENFORCED_ALLOWED",
    }


def test_l2_audit_observation_preserves_only_genuine_legacy_absence() -> None:
    from backend_nautilus.backtest.l2_runner import macro_evaluation_observation_for_audit

    assert macro_evaluation_observation_for_audit(SimpleNamespace()) == {
        "macro_evaluation_decision_counts": None,
        "last_macro_evaluation_decision": None,
    }
    with pytest.raises(ValueError, match="macro evaluation observation"):
        macro_evaluation_observation_for_audit(SimpleNamespace(
            macro_evaluation_decision_counts={}, last_macro_evaluation_decision="ENFORCED_ALLOWED",
        ))
