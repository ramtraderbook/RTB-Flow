"""Tests for Stream A' — native exit order rejection/denial handling.

Change: nautilus-paper-unattended · Stream A' (dead-man / native exit-order rejection)

Design contract:
  - on_order_rejected / on_order_denied: re-assert close when an in-flight exit
    is rejected/denied; bounded retries (MAX=3); no wall-clock; no silent clear.
  - _pending_native_exit is NEVER cleared by rejection handlers — only by
    on_position_closed (full close) or _record_native_partial_close (TP1 partial).
  - If retry ceiling exhausted: CRITICAL log, flag stays set (position still open).
  - No in-flight exit (_pending_native_exit is None): handler is a safe no-op.

MUST run under .venv-nautilus:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_exit_rejection.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this file
(under backend_nautilus/tests/) is NOT collected by a bare `pytest` run.
"""
from __future__ import annotations

import ast
import inspect
import math
import textwrap

import pytest

from nautilus_trader.model.identifiers import InstrumentId

import backend_nautilus.signals.yaml_signal_strategy as strategy_mod
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)
from backend_nautilus.signals.exit_manager import ExitSignal, OpenPosition
from backend_nautilus.signals.models import Signal, SignalType


def _build_strategy(initial_capital: float = 1_000.0, leverage: int = 5) -> YAMLSignalStrategy:
    """Kernel-free strategy builder (mirrors test_paper_unattended_ac._build_strategy)."""
    cfg = BacktestConfig(strategy_file="", initial_capital=initial_capital, leverage=leverage)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


class _FakeRejectedEvent:
    """Minimal stand-in for OrderRejected/OrderDenied with a reason attribute."""

    def __init__(self, reason: str = "MARGIN_INSUFFICIENT") -> None:
        self.reason = reason


class _FakeOrderFactory:
    def __init__(self) -> None:
        self.orders: list[dict] = []

    def market(self, **kwargs) -> dict:
        self.orders.append(kwargs)
        return kwargs


class _FakeLogger:
    def __init__(self) -> None:
        self.critical_messages: list[str] = []

    def critical(self, message: str, *args: object, **kwargs: object) -> None:
        self.critical_messages.append(message % args if args else message)

    def warning(self, *args: object, **kwargs: object) -> None:
        pass

    def debug(self, *args: object, **kwargs: object) -> None:
        pass

    def info(self, *args: object, **kwargs: object) -> None:
        pass


class _FailingOrderFactory:
    def market(self, **kwargs) -> dict:
        raise RuntimeError("order creation failed")


class _StaticExitManager:
    def __init__(self, exit_signal: ExitSignal) -> None:
        self.exit_signal = exit_signal

    def check_exit(self, **kwargs) -> ExitSignal:
        return self.exit_signal


def _open_position(direction: str = "LONG") -> OpenPosition:
    return OpenPosition(
        strategy_name="test_strategy",
        direction=direction,
        entry_price=100.0,
        entry_time_ms=1_000.0,
        initial_sl=95.0,
        current_sl=95.0,
        tp1_price=110.0,
        tp2_price=120.0,
        position_size_pct=100.0,
        convergence_score=80,
    )


def _entry_signal(signal_type: SignalType = SignalType.LONG) -> Signal:
    return Signal(
        type=signal_type,
        strategy_name="test_strategy",
        timestamp=1_000.0,
        price=100.0,
        convergence_score=80,
        market_mode="trend",
        evaluation=None,
    )


class TestNativeEntryRollback:
    """Native entry failures/rejections must not leave false-open state behind."""

    def test_entry_submit_exception_rolls_back_tentative_state(self, monkeypatch: pytest.MonkeyPatch) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy._current_position = _open_position()
        factory = _FakeOrderFactory()
        monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)

        def fail_submit(self: YAMLSignalStrategy, order: object) -> None:
            raise RuntimeError("venue submit failed")

        monkeypatch.setattr(YAMLSignalStrategy, "submit_order", fail_submit, raising=True)

        result = strategy._submit_native_entry(_entry_signal(), price=100.0, now_ms=1_000.0)

        assert result is False
        assert strategy._current_position is None
        assert strategy._pending_native_entry is None


class TestResumeFiniteExtremes:
    def test_resume_defaults_missing_extremes_to_entry_price(self) -> None:
        strategy = _build_strategy()

        strategy.reconcile_resume({
            "strategy_name": "test_strategy",
            "side": "LONG",
            "entry_price": 50_000.0,
            "entry_time_ms": 1_000.0,
            "initial_sl": 49_000.0,
            "current_sl": 49_000.0,
            "tp1_price": 51_000.0,
            "lowest_price": math.inf,
        })

        assert strategy._current_position is not None
        assert strategy._current_position.highest_price == pytest.approx(50_000.0)
        assert strategy._current_position.lowest_price == pytest.approx(50_000.0)

    def test_entry_rejection_rolls_back_tentative_open_state(self) -> None:
        strategy = _build_strategy()
        strategy._current_position = _open_position()
        strategy._pending_native_entry = {
            "strategy_name": "test_strategy",
            "intended_price": 100.0,
            "intended_time": 1_000.0,
        }

        strategy.on_order_rejected(_FakeRejectedEvent("ENTRY_REJECTED"))

        assert strategy._current_position is None
        assert strategy._pending_native_entry is None


class TestFullExitRejected:
    """Full-close exit order is rejected → close re-asserted, gate still holds."""

    def test_full_exit_rejected_reasserts_close(self) -> None:
        """on_order_rejected with in-flight full exit → close_all_positions called once."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {
            "reason": "take_profit",
            "intended_price": 100.0,
            "close_pct": 100.0,
        }
        strategy._pending_native_exit_reason = "take_profit"
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        close_calls: list = []
        strategy.close_all_positions = lambda iid: close_calls.append(iid)

        strategy.on_order_rejected(_FakeRejectedEvent("MARGIN_INSUFFICIENT"))

        assert len(close_calls) == 1, "close_all_positions must be called once on rejection"

    def test_full_exit_rejected_does_not_clear_pending_flag(self) -> None:
        """on_order_rejected must NOT clear _pending_native_exit — position still open."""
        strategy = _build_strategy()
        flag = {"reason": "take_profit", "intended_price": 100.0, "close_pct": 100.0}
        strategy._pending_native_exit = flag
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy.close_all_positions = lambda iid: None

        strategy.on_order_rejected(_FakeRejectedEvent())

        assert strategy._pending_native_exit is flag, "_pending_native_exit must NOT be cleared"

    def test_gate_still_holds_after_rejection_reassert(self) -> None:
        """After rejection re-assert, _evaluate() is still blocked by the pending flag."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {
            "reason": "take_profit",
            "intended_price": 100.0,
            "close_pct": 100.0,
        }
        strategy._current_position = None
        strategy._strategies = {}  # isolate the gate check
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy.close_all_positions = lambda iid: None

        strategy.on_order_rejected(_FakeRejectedEvent())

        before = len(strategy.signals)
        strategy._evaluate(now_ms=1_000.0)
        assert len(strategy.signals) == before, "re-entry gate must still block after re-assert"

    def test_denied_handler_reasserts_close(self) -> None:
        """on_order_denied with in-flight exit → same re-assert behavior as on_order_rejected."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {
            "reason": "take_profit",
            "intended_price": 100.0,
            "close_pct": 100.0,
        }
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        close_calls: list = []
        strategy.close_all_positions = lambda iid: close_calls.append(iid)

        strategy.on_order_denied(_FakeRejectedEvent("MAX_ORDER_RATE_EXCEEDED"))

        assert len(close_calls) == 1, "on_order_denied must also re-assert the close"
        assert strategy._pending_native_exit is not None, "flag must NOT be cleared"


class TestPartialExitRejected:
    """TP1 partial exit order is rejected → close re-asserted for remaining position."""

    def test_partial_exit_rejected_without_quantity_preserves_gate(self) -> None:
        """In-flight PARTIAL exit rejected without quantity basis must not flatten."""
        strategy = _build_strategy()
        flag = {
            "reason": "take_profit_1",
            "intended_price": 100.0,
            "close_pct": 50.0,
        }
        strategy._pending_native_exit = flag
        strategy._pending_native_exit_reason = "take_profit_1"
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        strategy.close_all_positions = lambda iid: pytest.fail("partial rejection must not flatten")

        strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

        assert strategy._pending_native_exit is flag

    def test_partial_exit_denied_without_quantity_preserves_gate(self) -> None:
        """In-flight PARTIAL exit denied without quantity basis must not flatten."""
        strategy = _build_strategy()
        flag = {
            "reason": "take_profit_1",
            "intended_price": 100.0,
            "close_pct": 50.0,
        }
        strategy._pending_native_exit = flag
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        strategy.close_all_positions = lambda iid: pytest.fail("partial denial must not flatten")

        strategy.on_order_denied(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

        assert strategy._pending_native_exit is flag

    def test_partial_exit_rejected_legacy_contract_removed(self) -> None:
        """Regression guard: partial rejection no longer calls close_all_positions."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {
            "reason": "take_profit_1",
            "intended_price": 100.0,
            "close_pct": 50.0,
        }
        strategy._pending_native_exit_reason = "take_profit_1"
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        close_calls: list = []
        strategy.close_all_positions = lambda iid: close_calls.append(iid)

        strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

        assert len(close_calls) == 0, "partial exit rejection must not flatten"
        assert strategy._pending_native_exit is not None, "_pending_native_exit must NOT be cleared"

    def test_partial_exit_denied_legacy_contract_removed(self) -> None:
        """Regression guard: partial denial no longer calls close_all_positions."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {
            "reason": "take_profit_1",
            "intended_price": 100.0,
            "close_pct": 50.0,
        }
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        close_calls: list = []
        strategy.close_all_positions = lambda iid: close_calls.append(iid)

        strategy.on_order_denied(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

        assert len(close_calls) == 0
        assert strategy._pending_native_exit is not None

    def test_partial_exit_rejected_retries_same_reduce_only_intent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """TP1 rejection retries the same partial reduce-only order, not full flatten."""
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        pos = _open_position("LONG")
        strategy._current_position = pos
        strategy._native_open_trade = {"entry_quantity": 2.0}
        strategy._pending_native_exit = {
            "reason": "take_profit_1",
            "intended_price": 100.0,
            "exit_price": 110.0,
            "intended_time": 1_000.0,
            "close_pct": 50.0,
        }
        factory = _FakeOrderFactory()
        monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)
        submitted: list[dict] = []
        monkeypatch.setattr(YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True)
        strategy.close_all_positions = lambda iid: pytest.fail("partial retry must not flatten")

        strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

        assert len(submitted) == 1
        assert submitted[0]["reduce_only"] is True
        assert str(submitted[0]["quantity"]) == "1.000"
        assert strategy._current_position is pos
        assert pos.tp1_hit is False
        assert pos.remaining_pct == 100.0
        assert strategy._pending_native_exit["close_pct"] == 50.0

    def test_partial_exit_retry_submit_failure_preserves_gate_and_logs_critical(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Retry submission failure must not escape the rejection handler or clear the gate."""
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy._current_position = _open_position("LONG")
        strategy._native_open_trade = {"entry_quantity": 2.0}
        flag = {
            "reason": "take_profit_1",
            "intended_price": 100.0,
            "exit_price": 110.0,
            "intended_time": 1_000.0,
            "close_pct": 50.0,
        }
        strategy._pending_native_exit = flag
        factory = _FakeOrderFactory()
        monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)

        def fail_submit(self: YAMLSignalStrategy, order: object) -> None:
            raise RuntimeError("venue unavailable")

        monkeypatch.setattr(YAMLSignalStrategy, "submit_order", fail_submit, raising=True)
        strategy.close_all_positions = lambda iid: pytest.fail("partial retry must not flatten")
        fake_logger = _FakeLogger()
        monkeypatch.setattr(strategy_mod, "logger", fake_logger)

        strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

        assert strategy._pending_native_exit is flag
        assert strategy._pending_native_exit["quantity"] == 1.0
        assert any("Manual intervention required" in message for message in fake_logger.critical_messages)

    def test_partial_exit_retry_exhaustion_preserves_gate_and_logs_critical(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy._current_position = _open_position("LONG")
        strategy._native_open_trade = {"entry_quantity": 2.0}
        flag = {
            "reason": "take_profit_1",
            "intended_price": 100.0,
            "exit_price": 110.0,
            "intended_time": 1_000.0,
            "close_pct": 50.0,
        }
        strategy._pending_native_exit = flag
        factory = _FakeOrderFactory()
        monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)
        submitted: list[dict] = []
        monkeypatch.setattr(YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True)
        strategy.close_all_positions = lambda iid: pytest.fail("partial retry must not flatten")
        fake_logger = _FakeLogger()
        monkeypatch.setattr(strategy_mod, "logger", fake_logger)

        for _ in range(YAMLSignalStrategy._MAX_EXIT_REJECTION_RETRIES + 1):
            strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

        assert len(submitted) == YAMLSignalStrategy._MAX_EXIT_REJECTION_RETRIES
        assert strategy._pending_native_exit is flag
        assert any("Manual intervention required" in message for message in fake_logger.critical_messages)


class TestInitialPartialExitSubmission:
    """Initial TP1 partial-exit submission failures must preserve the re-entry gate."""

    @pytest.mark.parametrize("failure_mode", ["order_factory", "submit_order"])
    def test_initial_partial_exit_submission_failure_preserves_gate_and_logs_critical(
        self,
        failure_mode: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy._current_position = _open_position("LONG")
        strategy._native_open_trade = {"entry_quantity": 2.0}
        fake_logger = _FakeLogger()
        monkeypatch.setattr(strategy_mod, "logger", fake_logger)

        if failure_mode == "order_factory":
            monkeypatch.setattr(
                YAMLSignalStrategy,
                "order_factory",
                property(lambda self: _FailingOrderFactory()),
                raising=False,
            )
            monkeypatch.setattr(
                YAMLSignalStrategy,
                "submit_order",
                lambda self, order: pytest.fail("submit_order should not run after order creation failure"),
                raising=True,
            )
        else:
            factory = _FakeOrderFactory()
            monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)

            def fail_submit(self: YAMLSignalStrategy, order: object) -> None:
                raise RuntimeError("venue unavailable")

            monkeypatch.setattr(YAMLSignalStrategy, "submit_order", fail_submit, raising=True)

        strategy._submit_native_exit(
            ExitSignal(reason="take_profit_1", exit_price=110.0, close_pct=50.0),
            price=110.0,
            now_ms=1_000.0,
        )

        assert strategy._pending_native_exit is not None
        assert strategy._pending_native_exit_reason == "take_profit_1"
        assert strategy._pending_native_exit["close_pct"] == 50.0
        assert strategy._pending_native_exit["quantity"] == 1.0
        assert any("Manual intervention required" in message for message in fake_logger.critical_messages)

    def test_partial_exit_quantity_basis_unavailable_preserves_gate_and_reason(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy._current_position = _open_position("LONG")
        strategy._native_open_trade = None
        fake_logger = _FakeLogger()
        monkeypatch.setattr(strategy_mod, "logger", fake_logger)
        monkeypatch.setattr(
            YAMLSignalStrategy,
            "order_factory",
            property(lambda self: pytest.fail("order_factory must not run without quantity basis")),
            raising=False,
        )

        strategy._submit_native_exit(
            ExitSignal(reason="take_profit_1", exit_price=110.0, close_pct=50.0),
            price=110.0,
            now_ms=1_000.0,
        )

        # F2 fix: validate-before-state — _pending_native_exit is NOT set
        # when quantity basis is unavailable (prevents permanent gate wedge).
        assert strategy._pending_native_exit is None
        assert strategy._pending_native_exit_reason is None
        assert any("quantity basis" in message for message in fake_logger.critical_messages)

    def test_check_exit_partial_submit_failure_does_not_mutate_inline(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        pos = _open_position("LONG")
        strategy._current_position = pos
        strategy._native_open_trade = {"entry_quantity": 2.0}
        strategy._exit_manager = _StaticExitManager(
            ExitSignal(reason="take_profit_1", exit_price=110.0, close_pct=50.0)
        )
        factory = _FakeOrderFactory()
        monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)

        def fail_submit(self: YAMLSignalStrategy, order: object) -> None:
            raise RuntimeError("venue unavailable")

        monkeypatch.setattr(YAMLSignalStrategy, "submit_order", fail_submit, raising=True)

        result = strategy._check_exit_at_price(price=110.0, timestamp=1_000.0)

        assert result is False
        assert strategy._current_position is pos
        assert pos.tp1_hit is False
        assert pos.remaining_pct == 100.0

    def test_check_exit_partial_submit_success_blocks_duplicate_while_pending(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        pos = _open_position("LONG")
        strategy._current_position = pos
        strategy._native_open_trade = {"entry_quantity": 2.0}
        strategy._exit_manager = _StaticExitManager(
            ExitSignal(reason="take_profit_1", exit_price=110.0, close_pct=50.0)
        )
        factory = _FakeOrderFactory()
        monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)
        submitted: list[dict] = []
        monkeypatch.setattr(YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True)

        result = strategy._check_exit_at_price(price=110.0, timestamp=1_000.0)
        pending = strategy._pending_native_exit
        duplicate_result = strategy._check_exit_at_price(price=110.0, timestamp=1_000.0)

        assert result is False
        assert duplicate_result is False
        assert len(submitted) == 1
        assert len(factory.orders) == 1
        assert strategy._current_position is pos
        assert pos.tp1_hit is False
        assert pos.remaining_pct == 100.0
        assert strategy._pending_native_exit is pending
        assert strategy._pending_native_exit["close_pct"] == 50.0


class TestBoundedRetries:
    """After MAX re-asserts: CRITICAL logged, flag stays set (position still open)."""

    def test_retries_within_ceiling_call_close(self) -> None:
        """Each rejection within the retry ceiling re-calls close_all_positions."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {
            "reason": "take_profit",
            "intended_price": 100.0,
            "close_pct": 100.0,
        }
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        close_calls: list = []
        strategy.close_all_positions = lambda iid: close_calls.append(iid)

        for _ in range(YAMLSignalStrategy._MAX_EXIT_REJECTION_RETRIES):
            strategy.on_order_rejected(_FakeRejectedEvent())

        assert len(close_calls) == YAMLSignalStrategy._MAX_EXIT_REJECTION_RETRIES

    def test_exhausted_retries_do_not_call_close(self) -> None:
        """After ceiling is exceeded, close_all_positions is NOT called again."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {
            "reason": "take_profit",
            "intended_price": 100.0,
            "close_pct": 100.0,
        }
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        close_calls: list = []
        strategy.close_all_positions = lambda iid: close_calls.append(iid)

        total = YAMLSignalStrategy._MAX_EXIT_REJECTION_RETRIES + 2
        for _ in range(total):
            strategy.on_order_rejected(_FakeRejectedEvent())

        # Only the first MAX calls should have triggered a re-assert
        assert len(close_calls) == YAMLSignalStrategy._MAX_EXIT_REJECTION_RETRIES

    def test_exhausted_retries_do_not_clear_flag(self) -> None:
        """After ceiling exceeded, _pending_native_exit must NOT be silently cleared."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {
            "reason": "take_profit",
            "intended_price": 100.0,
            "close_pct": 100.0,
        }
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy.close_all_positions = lambda iid: None

        for _ in range(YAMLSignalStrategy._MAX_EXIT_REJECTION_RETRIES + 1):
            strategy.on_order_rejected(_FakeRejectedEvent())

        assert strategy._pending_native_exit is not None, (
            "flag must NOT be silently cleared when retry ceiling is exhausted"
        )

    def test_rejection_count_resets_on_position_closed(self) -> None:
        """_native_exit_rejection_count resets to 0 when on_position_closed fires."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {
            "reason": "take_profit",
            "intended_price": 100.0,
            "close_pct": 100.0,
        }
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy.close_all_positions = lambda iid: None

        strategy.on_order_rejected(_FakeRejectedEvent())
        strategy.on_order_rejected(_FakeRejectedEvent())
        assert strategy._native_exit_rejection_count == 2

        # Simulate successful close: clear flag + trigger on_position_closed
        class _FakeEvent:
            pass

        strategy._native_open_trade = {"id": 1, "status": "OPEN", "entry_price": 100.0}
        strategy.on_position_closed(_FakeEvent())

        assert strategy._native_exit_rejection_count == 0, (
            "_native_exit_rejection_count must reset to 0 after on_position_closed"
        )


class TestNoInflightExitIsNoop:
    """Rejection with NO in-flight exit (_pending_native_exit is None) → no-op."""

    def test_rejected_no_inflight_does_not_call_close(self) -> None:
        """on_order_rejected with _pending_native_exit=None must not touch positions."""
        strategy = _build_strategy()
        strategy._pending_native_exit = None
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        close_calls: list = []
        strategy.close_all_positions = lambda iid: close_calls.append(iid)

        strategy.on_order_rejected(_FakeRejectedEvent())

        assert len(close_calls) == 0, "close_all_positions must NOT be called with no pending exit"

    def test_rejected_no_inflight_leaves_flag_none(self) -> None:
        """on_order_rejected with no in-flight exit must not alter _pending_native_exit."""
        strategy = _build_strategy()
        strategy._pending_native_exit = None

        class _FakeEvent:
            reason = "MARGIN_INSUFFICIENT"

        strategy.on_order_rejected(_FakeEvent())

        assert strategy._pending_native_exit is None

    def test_denied_no_inflight_is_noop(self) -> None:
        """on_order_denied with _pending_native_exit=None must not touch positions."""
        strategy = _build_strategy()
        strategy._pending_native_exit = None
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        close_calls: list = []
        strategy.close_all_positions = lambda iid: close_calls.append(iid)

        strategy.on_order_denied(_FakeRejectedEvent("SOME_REASON"))

        assert len(close_calls) == 0


class TestNoWallClockInHandlers:
    """The rejection handlers must not call time.monotonic/datetime.now (fidelity rule)."""

    @pytest.mark.parametrize("method_name", [
        "on_order_rejected",
        "on_order_denied",
        "_handle_exit_rejection",
    ])
    def test_no_wall_clock(self, method_name: str) -> None:
        method = getattr(YAMLSignalStrategy, method_name, None)
        if method is None:
            pytest.skip(f"Method {method_name} not found — implementation required")

        source = textwrap.dedent(inspect.getsource(method))
        tree = ast.parse(source)

        forbidden_calls: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = None
                if isinstance(func, ast.Attribute):
                    name = func.attr
                elif isinstance(func, ast.Name):
                    name = func.id
                if name in ("monotonic", "now", "time") and isinstance(func, ast.Attribute):
                    forbidden_calls.append(f"{method_name}:{name}")

        assert forbidden_calls == [], (
            f"Wall-clock calls found in {method_name}: {forbidden_calls}"
        )

    def test_no_backtest_branch_in_handlers(self) -> None:
        """The rejection handlers must have no if-backtest branch (single code path)."""
        forbidden_identifiers = {"_sim", "backtest", "_live_mode", "is_backtest", "live_mode"}
        violations: list[str] = []

        for method_name in ("on_order_rejected", "on_order_denied", "_handle_exit_rejection"):
            method = getattr(YAMLSignalStrategy, method_name, None)
            if method is None:
                continue
            source = textwrap.dedent(inspect.getsource(method))
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, (ast.If, ast.IfExp)):
                    for name_node in ast.walk(node.test):
                        ident = None
                        if isinstance(name_node, ast.Name):
                            ident = name_node.id
                        elif isinstance(name_node, ast.Attribute):
                            ident = name_node.attr
                        if ident in forbidden_identifiers:
                            violations.append(f"{method_name}: {ident}")

        assert violations == [], (
            f"Rejection handlers contain backtest/live branches: {violations}"
        )


class _CidRejectedEvent:
    """Rejection/denial event carrying a client_order_id (bracket/compensating)."""

    def __init__(self, client_order_id: str, reason: str = "REDUCE_ONLY_REJECT") -> None:
        self.client_order_id = client_order_id
        self.reason = reason


class _FakePortfolio:
    def __init__(self, net: float) -> None:
        self._net = net

    def net_position(self, instrument_id: object) -> float:
        return self._net


class TestCompensatingFlattenRejection:
    """Finding A r3 gap: a REJECTED/DENIED compensating overfill-flatten must
    clear the in-flight flag and re-arm the overfill guard, else the guard
    silently no-ops the CRITICAL naked-reverse fix for the rest of the run."""

    def test_compensating_flatten_denied_re_arms_guard(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        comp_cid = "COMPENSATING-FLATTEN-1"
        strategy._native_compensating_close_ids = {comp_cid}
        strategy._native_overfill_flatten_in_flight = True
        # No in-flight normal exit — this is purely the compensating path.
        strategy._pending_native_exit = None
        fake_logger = _FakeLogger()
        monkeypatch.setattr(strategy_mod, "logger", fake_logger)

        strategy.on_order_denied(_CidRejectedEvent(comp_cid))

        # Flag cleared + id removed → guard re-armed.
        assert strategy._native_overfill_flatten_in_flight is False
        assert comp_cid not in strategy._native_compensating_close_ids
        assert any(
            "compensating overfill-flatten" in m for m in fake_logger.critical_messages
        ), fake_logger.critical_messages

    def test_compensating_flatten_rejected_re_arms_guard(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        comp_cid = "COMPENSATING-FLATTEN-2"
        strategy._native_compensating_close_ids = {comp_cid}
        strategy._native_overfill_flatten_in_flight = True
        strategy._pending_native_exit = None
        monkeypatch.setattr(strategy_mod, "logger", _FakeLogger())

        strategy.on_order_rejected(_CidRejectedEvent(comp_cid))

        assert strategy._native_overfill_flatten_in_flight is False
        assert comp_cid not in strategy._native_compensating_close_ids

    def test_subsequent_overfill_flattens_after_rejection_re_arm(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """After the flag is re-armed, a LATER overfill must submit a fresh
        compensating flatten (FAIL-before: latched flag → guard no-ops)."""
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy._native_bracket_exits = True
        first_cid = "COMPENSATING-FLATTEN-3"
        strategy._native_compensating_close_ids = {first_cid}
        strategy._native_overfill_flatten_in_flight = True
        strategy._pending_native_exit = None
        monkeypatch.setattr(strategy_mod, "logger", _FakeLogger())

        # First flatten is denied → guard re-armed.
        strategy.on_order_denied(_CidRejectedEvent(first_cid))
        assert strategy._native_overfill_flatten_in_flight is False

        # Now a SL overfill leaves a naked reverse (net < 0 after a SELL exit).
        class _Order:
            def __init__(self, cid: str) -> None:
                self.client_order_id = cid

        factory = _FakeOrderFactory()

        def _market(**kwargs):
            order = _Order("COMPENSATING-FLATTEN-4")
            factory.orders.append(kwargs)
            return order

        factory.market = _market  # type: ignore[assignment]
        monkeypatch.setattr(
            YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False
        )
        submitted: list = []
        monkeypatch.setattr(
            YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True
        )
        strategy.portfolio_obj = _FakePortfolio(-0.005)
        monkeypatch.setattr(
            YAMLSignalStrategy, "portfolio", property(lambda self: self.portfolio_obj), raising=False
        )

        from nautilus_trader.model.enums import OrderSide

        strategy._guard_bracket_overfill_flip({"order_side": OrderSide.SELL.value})

        # Guard was re-armed → it submitted a new flatten (would be 0 if latched).
        assert len(submitted) == 1, "re-armed guard must submit a fresh flatten"
        assert strategy._native_overfill_flatten_in_flight is True


class TestNativeExitConfirmations:
    def test_confirmed_partial_position_changed_updates_logical_position_and_clears_pending(self) -> None:
        strategy = _build_strategy()
        pos = _open_position("LONG")
        strategy._current_position = pos
        strategy._pending_native_exit = {
            "reason": "take_profit_1",
            "intended_price": 110.0,
            "exit_price": 110.0,
            "intended_time": 1_000.0,
            "close_pct": 50.0,
        }
        strategy._pending_native_exit_reason = "take_profit_1"
        strategy._native_open_trade = {
            "id": 1,
            "strategy_name": "test_strategy",
            "entry_time": 1_000.0,
            "entry_price": 100.0,
            "entry_quantity": 2.0,
            "entry_fee": 0.0,
            "entry_side": "BUY",
            "exit_fill_quantity": 1.0,
            "status": "OPEN",
        }

        class _PositionChangedEvent:
            position_id = "P-1"
            quantity = 1.0
            price = 110.0
            realized_pnl = 10.0

        strategy.on_position_changed(_PositionChangedEvent())

        assert strategy._current_position is pos
        assert pos.tp1_hit is True
        assert pos.remaining_pct == 50.0
        assert strategy._pending_native_exit is None
        assert strategy._pending_native_exit_reason is None

    def test_confirmed_position_closed_clears_logical_position_and_pending_gate(self) -> None:
        strategy = _build_strategy()
        strategy._current_position = _open_position("LONG")
        strategy._pending_native_exit = {
            "reason": "take_profit",
            "intended_price": 110.0,
            "close_pct": 100.0,
        }
        strategy._pending_native_exit_reason = "take_profit"
        strategy._native_open_trade = {
            "id": 1,
            "status": "OPEN",
            "entry_price": 100.0,
        }

        class _PositionClosedEvent:
            position_id = "P-1"
            price = 110.0
            realized_pnl = 10.0

        strategy.on_position_closed(_PositionClosedEvent())

        assert strategy._current_position is None
        assert strategy._pending_native_exit is None
        assert strategy._pending_native_exit_reason is None


class TestNativeStopForceClose:
    def test_on_stop_native_close_failure_preserves_position_pending_gate_and_logs_critical(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        pos = _open_position("LONG")
        strategy._current_position = pos
        fake_logger = _FakeLogger()
        monkeypatch.setattr(strategy_mod, "logger", fake_logger)

        def fail_close(iid: InstrumentId) -> None:
            raise RuntimeError("close unavailable")

        strategy.close_all_positions = fail_close

        strategy.on_stop()

        assert strategy._current_position is pos
        assert strategy._pending_native_exit is not None
        assert strategy._pending_native_exit["reason"] == "end_of_data_force_close"
        assert strategy._pending_native_exit_reason == "end_of_data_force_close"
        assert any("Manual intervention required" in message for message in fake_logger.critical_messages)

    def test_on_stop_preserves_existing_partial_pending_exit_without_second_submit(self) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        pos = _open_position("LONG")
        strategy._current_position = pos
        pending = {
            "reason": "take_profit_1",
            "intended_price": 100.0,
            "exit_price": 110.0,
            "intended_time": 1_000.0,
            "close_pct": 50.0,
        }
        strategy._pending_native_exit = pending
        strategy._pending_native_exit_reason = "take_profit_1"
        close_calls: list[InstrumentId] = []
        strategy.close_all_positions = lambda iid: close_calls.append(iid)

        strategy.on_stop()

        assert close_calls == []
        assert strategy._current_position is pos
        assert strategy._pending_native_exit is pending
        assert strategy._pending_native_exit_reason == "take_profit_1"


class TestFullExitCloseFailures:
    def test_initial_full_exit_close_failure_preserves_pending_gate_and_logs_critical(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        fake_logger = _FakeLogger()
        monkeypatch.setattr(strategy_mod, "logger", fake_logger)

        def fail_close(iid: InstrumentId) -> None:
            raise RuntimeError("close unavailable")

        strategy.close_all_positions = fail_close

        strategy._submit_native_exit(
            ExitSignal(reason="take_profit", exit_price=110.0, close_pct=100.0),
            price=110.0,
            now_ms=1_000.0,
        )

        assert strategy._pending_native_exit is not None
        assert strategy._pending_native_exit_reason == "take_profit"
        assert any("Manual intervention required" in message for message in fake_logger.critical_messages)

    def test_retry_full_exit_close_failure_preserves_pending_gate_and_logs_critical(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        flag = {
            "reason": "take_profit",
            "intended_price": 100.0,
            "close_pct": 100.0,
        }
        strategy._pending_native_exit = flag
        strategy._pending_native_exit_reason = "take_profit"
        fake_logger = _FakeLogger()
        monkeypatch.setattr(strategy_mod, "logger", fake_logger)

        def fail_close(iid: InstrumentId) -> None:
            raise RuntimeError("close unavailable")

        strategy.close_all_positions = fail_close

        strategy.on_order_rejected(_FakeRejectedEvent("REJECTED"))

        assert strategy._pending_native_exit is flag
        assert strategy._pending_native_exit_reason == "take_profit"
        assert any("Manual intervention required" in message for message in fake_logger.critical_messages)

    def test_check_exit_full_close_failure_does_not_clear_position_inline(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        pos = _open_position("LONG")
        strategy._current_position = pos
        strategy._exit_manager = _StaticExitManager(
            ExitSignal(reason="take_profit", exit_price=110.0, close_pct=100.0)
        )
        fake_logger = _FakeLogger()
        monkeypatch.setattr(strategy_mod, "logger", fake_logger)

        def fail_close(iid: InstrumentId) -> None:
            raise RuntimeError("close unavailable")

        strategy.close_all_positions = fail_close

        result = strategy._check_exit_at_price(price=110.0, timestamp=1_000.0)

        assert result is False
        assert strategy._current_position is pos
        assert strategy._pending_native_exit is not None
        assert strategy._pending_native_exit_reason == "take_profit"
        assert any("Manual intervention required" in message for message in fake_logger.critical_messages)

    def test_check_exit_full_close_success_clears_gate_preserves_reason(self) -> None:
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy._current_position = _open_position("LONG")
        strategy._exit_manager = _StaticExitManager(
            ExitSignal(reason="take_profit", exit_price=110.0, close_pct=100.0)
        )
        close_calls: list[InstrumentId] = []
        strategy.close_all_positions = lambda iid: close_calls.append(iid)

        result = strategy._check_exit_at_price(price=110.0, timestamp=1_000.0)

        assert result is True
        assert len(close_calls) == 1
        # Backtest synchronous close: _process_exit_inline clears both gate
        # flags (_current_position + _pending_native_exit) so the unified
        # mode-agnostic gate permits same-bar re-entry.
        # _pending_native_exit_reason is preserved for on_position_closed
        # ledger entry.
        assert strategy._current_position is None
        assert strategy._pending_native_exit is None
        assert strategy._pending_native_exit_reason == "take_profit"


class TestStalePositionClosedAfterSameBarReentry:
    """FIX A1c: stale async on_position_closed must not touch the new position."""

    def test_stale_close_does_not_corrupt_new_open_trade(self) -> None:
        strategy = _build_strategy()
        strategy._current_position = _open_position("LONG")
        strategy._pending_native_exit_reason = "max_hold_time"
        strategy._native_open_trade = {
            "id": 1,
            "position_id": "POS-A",
            "entry_position_id": "POS-A",
            "status": "OPEN",
            "strategy_name": "test",
        }
        strategy._native_ledger.record_trade(strategy._native_open_trade)

        strategy._process_exit_inline(
            ExitSignal(reason="max_hold_time", exit_price=100.0, close_pct=100.0)
        )
        assert strategy._native_open_trade is None
        assert strategy._native_ledger_trade_pending_close is not None
        assert strategy._native_ledger_trade_pending_close["position_id"] == "POS-A"

        strategy._native_trade_counter = 1
        strategy._native_open_trade = {
            "id": 2,
            "position_id": "POS-B",
            "entry_position_id": "POS-B",
            "status": "OPEN",
            "strategy_name": "test",
        }
        strategy._native_ledger.record_trade(strategy._native_open_trade)
        strategy._open_native_position_id = strategy._TENTATIVE_POSITION_ID
        strategy._current_position = _open_position("LONG")
        strategy._pending_native_exit = {"reason": "bracket_fill", "close_pct": 100.0}
        pending_ref = strategy._native_ledger_trade_pending_close

        strategy.on_position_closed(
            {"position_id": "POS-A", "realized_pnl": 12.5, "ts_event": 9_000_000_000}
        )

        assert strategy._native_open_trade["status"] == "OPEN"
        assert strategy._native_open_trade["position_id"] == "POS-B"
        assert strategy._pending_native_exit is not None
        assert strategy._native_ledger_trade_pending_close is None
        assert pending_ref["status"] == "CLOSED"
        assert pending_ref["realized_pnl"] == 12.5
        assert pending_ref["exit_reason"] == "max_hold_time"

    def test_stale_exit_fill_does_not_corrupt_new_open_trade(self) -> None:
        """C1 hardening: a stale exit OrderFilled from a PRIOR position (POS-A) must
        NOT mutate the NEW position's (POS-B) ledger row. on_order_filled's exit
        branch now gates on position identity, like on_position_changed/closed."""
        strategy = _build_strategy()
        # POS-B is the currently tracked open trade (a same-bar re-entry already
        # happened; POS-A's close has not yet drained).
        strategy._current_position = _open_position("LONG")
        strategy._native_open_trade = {
            "id": 2,
            "position_id": "POS-B",
            "entry_position_id": "POS-B",
            "entry_side": "BUY",
            "status": "OPEN",
            "strategy_name": "test",
        }
        strategy._native_ledger.record_trade(strategy._native_open_trade)

        # A stale exit fill for POS-A (SELL, different position_id) arrives.
        strategy.on_order_filled({
            "position_id": "POS-A",
            "order_side": "SELL",
            "client_order_id": "STALE-EXIT-A",
            "order_id": "O-STALE",
            "price": 48_000.0,
            "quantity": 0.01,
            "commission": 0.5,
            "ts_event": 9_500_000_000,
        })

        # POS-B's exit fields must be untouched (the stale fill was skipped).
        assert strategy._native_open_trade["position_id"] == "POS-B"
        assert strategy._native_open_trade["status"] == "OPEN"
        assert "exit_fill_price" not in strategy._native_open_trade
        assert "exit_fee" not in strategy._native_open_trade
        assert "exit_order_id" not in strategy._native_open_trade
