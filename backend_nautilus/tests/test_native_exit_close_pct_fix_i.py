"""FIX I — close_pct None-coercion footgun in _submit_native_exit.

``close_pct = float(exit_signal.close_pct or 100.0)`` treated a genuine 0.0 as
falsy and silently promoted it to a FULL (100%) close. A 0% close must stay a
no-op; only a missing (None) close_pct should default to 100.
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


def _build_strategy() -> YAMLSignalStrategy:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def _open_position() -> OpenPosition:
    return OpenPosition(
        strategy_name="s", direction="LONG",
        entry_price=100.0, entry_time_ms=1_000.0,
        initial_sl=95.0, current_sl=95.0,
        tp1_price=110.0, tp2_price=120.0,
    )


def test_zero_close_pct_is_noop_not_full_close():
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position()
    strategy._native_bracket_exits = False
    strategy._sim = None

    close_all_calls: list = []
    strategy.close_all_positions = lambda iid: close_all_calls.append(iid)

    result = strategy._submit_native_exit(
        ExitSignal(reason="take_profit_1", exit_price=110.0, close_pct=0.0),
        price=110.0,
        now_ms=1_000.0,
    )

    assert close_all_calls == [], "a 0% close must NOT trigger a full close_all_positions"
    assert result is False, "a 0% close is a no-op → returns False"


def test_zero_close_pct_in_bracket_mode_does_not_cancel_brackets():
    """FIX I R2 (ordering): in DEFAULT native-bracket mode a genuine 0.0 close must
    NOT cancel the protective SL/TP before no-op'ing. The old ordering ran
    `_cancel_bracket_orders` BEFORE the <=0 check, stripping the position's
    protection and leaving it OPEN and NAKED (same class FIX J closed for the gate).
    """
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position()
    # DEFAULT native-bracket execution: brackets owned by the SimulatedExchange.
    strategy._native_bracket_exits = True
    strategy._sim = None

    cancel_calls: list = []
    strategy._cancel_bracket_orders = lambda *a, **k: cancel_calls.append((a, k))
    close_all_calls: list = []
    strategy.close_all_positions = lambda iid: close_all_calls.append(iid)

    result = strategy._submit_native_exit(
        ExitSignal(reason="take_profit_1", exit_price=110.0, close_pct=0.0),
        price=110.0,
        now_ms=1_000.0,
    )

    assert result is False, "a 0% close is a no-op → returns False"
    assert cancel_calls == [], (
        "a 0% close must NOT cancel the protective brackets (would strand the "
        "position naked)"
    )
    assert close_all_calls == [], "a 0% close must NOT trigger a full close_all_positions"
    assert strategy._pending_native_exit is None, "no pending exit state may be set"
    assert strategy._pending_native_exit_reason is None


def test_none_close_pct_defaults_to_full_close():
    """A missing (None) close_pct still defaults to a full 100% close."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position()
    strategy._native_bracket_exits = False
    strategy._sim = None

    close_all_calls: list = []
    strategy.close_all_positions = lambda iid: close_all_calls.append(iid)
    # avoid the inline post-close bookkeeping needing a real engine
    strategy._process_exit_inline = lambda es: None

    strategy._submit_native_exit(
        ExitSignal(reason="max_hold", exit_price=100.0, close_pct=None),
        price=100.0,
        now_ms=1_000.0,
    )

    assert len(close_all_calls) == 1, "None close_pct must default to a full close"
