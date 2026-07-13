"""FIX J — ExecutionGate.allow_exit must be checked BEFORE cancelling brackets.

In ``_submit_native_exit`` the native SL/TP bracket cancel ran before the
ExecutionGate allow_exit check. If a gate ever refused the exit, the brackets
would already be cancelled with no exit dispatched — leaving the position
unprotected. The gate check must run at the TOP of the method.

Backtest/paper (gate is None) behavior is unchanged.
"""
from __future__ import annotations

from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.exit_manager import ExitSignal, OpenPosition
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


class _DenyGate:
    def allow_exit(self, symbol=None) -> bool:
        return False

    def allow_entry(self, symbol=None) -> bool:
        return False


def _build_strategy(gate) -> YAMLSignalStrategy:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
            execution_gate=gate,
        )
    )


def _open_position() -> OpenPosition:
    return OpenPosition(
        strategy_name="s", direction="LONG",
        entry_price=100.0, entry_time_ms=1_000.0,
        initial_sl=95.0, current_sl=95.0,
        tp1_price=110.0, tp2_price=120.0,
    )


def test_refused_exit_does_not_cancel_brackets():
    strategy = _build_strategy(_DenyGate())
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position()
    strategy._native_bracket_exits = True
    strategy._sim = None

    cancel_calls: list = []
    strategy._cancel_bracket_orders = lambda *a, **k: cancel_calls.append(1)

    result = strategy._submit_native_exit(
        ExitSignal(reason="max_hold", exit_price=100.0, close_pct=100.0),
        price=100.0,
        now_ms=1_000.0,
    )

    assert result is False, "a gate-refused exit must return False"
    assert cancel_calls == [], "brackets must NOT be cancelled when the gate refuses the exit"
