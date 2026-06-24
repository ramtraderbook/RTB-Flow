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
import textwrap

import pytest

from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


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

    def test_partial_exit_rejected_reasserts_close(self) -> None:
        """In-flight PARTIAL exit rejected → close_all_positions called to flatten remainder."""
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

        assert len(close_calls) == 1, "close_all_positions must be called for partial exit rejection"
        assert strategy._pending_native_exit is not None, "_pending_native_exit must NOT be cleared"

    def test_partial_exit_denied_reasserts_close(self) -> None:
        """In-flight PARTIAL exit denied → close_all_positions called."""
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

        assert len(close_calls) == 1
        assert strategy._pending_native_exit is not None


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
