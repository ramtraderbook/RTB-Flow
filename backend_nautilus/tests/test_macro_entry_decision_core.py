from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.backtest.simulator import TradeSimulator
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.models import (
    EvaluationResult,
    MACRO_ENTRY_DECISION_ABSENT,
    MacroEntryDecision,
    Signal,
    SignalCondition,
    SignalType,
    Strategy,
)
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator


class _Bridge:
    def __init__(self, value=10.0):
        self.value = value

    def get_module(self, _name):
        return object()

    def get(self, _module, _name):
        return self.value


def _strategy(value=1.0):
    return Strategy(
        name="macro-core",
        version="1",
        description="test",
        direction="LONG",
        required_conditions=[SignalCondition("general", "ohlcv_close", ">", value, "close")],
    )


def _context(now=1_000.0, *, valid=True, allowed=True, mode="RANGE"):
    return ContextState(
        evaluated_at=now,
        valid_until=now + 1 if valid else now,
        market_mode=mode,
        long_context_allowed=allowed,
        short_context_allowed=allowed,
    )


def _stale_context(now=1_000.0):
    return ContextState(
        evaluated_at=now - 14_700_001.0,
        valid_until=now + 1.0,
        market_mode="RANGE",
    )


def _signal(decision=MacroEntryDecision.ENFORCED_ALLOWED):
    return Signal(
        type=SignalType.LONG,
        strategy_name="macro-core",
        timestamp=1.0,
        price=100.0,
        position_size_pct=100.0,
        macro_entry_decision=decision,
    )


def _simulator():
    config = BacktestConfig(strategy_file="test", initial_capital=1_000.0, leverage=1)
    config.slippage_pct = config.maker_fee = config.taker_fee = 0.0
    return TradeSimulator(config)


def test_new_carriers_default_to_allowed_and_legacy_signatures_remain_valid():
    result = EvaluationResult("s", 1.0, 0, 0, False)
    signal = Signal(SignalType.HOLD, "s", 1.0, 1.0)
    assert result.macro_entry_decision is MacroEntryDecision.ENFORCED_ALLOWED
    assert result.market_mode_allows is True
    assert signal.macro_entry_decision is MacroEntryDecision.ENFORCED_ALLOWED


@pytest.mark.parametrize(
    ("context", "strategy", "expected"),
    [
        (None, _strategy(), MacroEntryDecision.ENFORCED_BLOCKED),
        (_context(), _strategy(), MacroEntryDecision.ENFORCED_ALLOWED),
        (_context(), _strategy(value=20.0), MacroEntryDecision.ENFORCED_ALLOWED),
        (_context(valid=False), _strategy(), MacroEntryDecision.ENFORCED_BLOCKED),
        (_stale_context(), _strategy(), MacroEntryDecision.ENFORCED_BLOCKED),
        (_context(allowed=False), _strategy(), MacroEntryDecision.ENFORCED_BLOCKED),
        (_context(mode="UNKNOWN"), _strategy(), MacroEntryDecision.ENFORCED_BLOCKED),
    ],
)
def test_evaluator_classifies_macro_context_and_condition_holds(context, strategy, expected):
    result = TriggerEvaluator(_Bridge()).evaluate_strategy(strategy, context, 1_000.0)
    assert result.macro_entry_decision is expected
    if context is None:
        assert result.market_mode == "UNKNOWN"
    assert result.signal == (
        "HOLD"
        if expected is MacroEntryDecision.ENFORCED_BLOCKED or strategy.required_conditions[0].value > 10
        else "LONG"
    )


@pytest.mark.parametrize("reason", ["critical_stale", "warmup_cooldown_after_gap"])
def test_non_macro_freshness_holds_remain_allowed(reason):
    evaluator = TriggerEvaluator(_Bridge())
    result = evaluator._make_hold(_strategy(), _context(), 1_000.0, reason)
    assert result.signal == "HOLD"
    assert result.macro_entry_decision is MacroEntryDecision.ENFORCED_ALLOWED


@pytest.mark.parametrize("decision", [MacroEntryDecision.ENFORCED_BLOCKED])
def test_simulator_rejects_explicit_non_allowed_decisions(decision):
    assert _simulator().on_signal(_signal(decision), 100.0, 1.0) is None


@pytest.mark.parametrize("decision", [None, "ENFORCED_BLOCKED", object()])
def test_present_untyped_decisions_reject_before_simulator_open(decision):
    signal = SimpleNamespace(type=SignalType.LONG, strategy_name="legacy", macro_entry_decision=decision)
    assert _simulator().on_signal(signal, 100.0, 1.0) is None


def test_legacy_signal_absence_opens_and_serializes_null_decision():
    signal = SimpleNamespace(type=SignalType.LONG, strategy_name="legacy")
    opened = _simulator().on_signal(signal, 100.0, 1.0)
    assert opened.macro_entry_decision is MACRO_ENTRY_DECISION_ABSENT
    assert opened.to_dict()["macro_entry_decision"] is None


def test_simulator_preserves_allowed_decision_across_open_partial_remainder_and_dict():
    sim = _simulator()
    opened = sim.on_signal(_signal(), 100.0, 1.0)
    partial = sim._partial_close(110.0, 2.0, "take_profit_1", 50.0)
    remainder = sim._close_position(120.0, 3.0, "take_profit_2")
    assert opened.macro_entry_decision is MacroEntryDecision.ENFORCED_ALLOWED
    assert partial.macro_entry_decision is MacroEntryDecision.ENFORCED_ALLOWED
    assert remainder.macro_entry_decision is MacroEntryDecision.ENFORCED_ALLOWED
    assert partial.to_dict()["macro_entry_decision"] == "ENFORCED_ALLOWED"


class _Trade:
    def __init__(self, decision=MACRO_ENTRY_DECISION_ABSENT, mode=""):
        self.pnl_net = 1.0
        self.is_winner = True
        self.entry_fee = self.exit_fee = 0.0
        self.convergence_score = 1
        self.market_mode = mode
        self.exit_reason = ""
        self.duration_seconds = 1.0
        self.capital_at_entry = None
        if decision is not MACRO_ENTRY_DECISION_ABSENT:
            self.macro_entry_decision = decision


def test_metrics_counts_enum_order_rejects_explicit_non_allowed_and_does_not_invent_legacy():
    allowed = _Trade(MacroEntryDecision.ENFORCED_ALLOWED, "RANGE")
    metrics = BacktestMetrics.calculate([allowed, _Trade()], 100.0, [])
    assert list(metrics["macro_trade_entry_decision_counts"]) == [
        "ENFORCED_ALLOWED", "ENFORCED_BLOCKED", "BYPASSED"
    ]
    assert metrics["macro_trade_entry_decision_counts"] == {
        "ENFORCED_ALLOWED": 1, "ENFORCED_BLOCKED": 0, "BYPASSED": 0
    }
    assert BacktestMetrics.calculate([], 100.0, [])["macro_trade_entry_decision_counts"] == {
        "ENFORCED_ALLOWED": 0, "ENFORCED_BLOCKED": 0, "BYPASSED": 0
    }
    with pytest.raises(ValueError, match="macro entry decision"):
        BacktestMetrics.calculate([_Trade(MacroEntryDecision.ENFORCED_BLOCKED)], 100.0, [])
    assert "" not in metrics["by_market_mode"]


@pytest.mark.parametrize("decision", [None, "ENFORCED_BLOCKED", object()])
def test_metrics_rejects_every_present_non_allowed_value(decision):
    with pytest.raises(ValueError, match="macro entry decision"):
        BacktestMetrics.calculate([_Trade(decision)], 100.0, [])


@pytest.mark.parametrize("decision", [None, "ENFORCED_BLOCKED", object(), MacroEntryDecision.ENFORCED_BLOCKED])
def test_event_ledger_proxy_rejects_present_malformed_decision_and_preserves_absence(decision):
    with pytest.raises(ValueError, match="macro entry decision"):
        BacktestMetrics.event_ledger_trade_proxy({"pnl_net": 1.0, "macro_entry_decision": decision})
    proxy = BacktestMetrics.event_ledger_trade_proxy({"pnl_net": 1.0})
    assert BacktestMetrics.calculate([proxy], 100.0, [])[
        "macro_trade_entry_decision_counts"
    ]["ENFORCED_ALLOWED"] == 0
