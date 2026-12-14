from types import SimpleNamespace
from unittest.mock import Mock
from unittest.mock import PropertyMock, patch

from backend_nautilus.signals.exit_manager import ExitSignal, OpenPosition
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy


def _bare_strategy() -> YAMLSignalStrategy:
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat.close_all_positions = Mock()
    strat.submit_order = Mock()
    strat._native_submitted_client_ids = set()
    strat._pending_native_exit_reason = None
    strat._pending_native_exit = None
    strat._last_bar_close_ms = 0.0
    # __new__ bypasses __init__, so attributes the exercised exit paths read must
    # be set explicitly. The native exit path reads _config.execution_gate
    # (_submit_native_exit) and _config.execution_mode/live_mode
    # (_record_native_end_of_data_synthetic_close); a bare SimpleNamespace mirrors
    # the production defaults without pulling in a full BacktestConfig.
    strat._config = SimpleNamespace(
        execution_mode="nautilus_trade_fill",
        live_mode=False,
        execution_gate=None,
    )
    strat._current_position = OpenPosition(
        strategy_name="s",
        direction="LONG",
        entry_price=50_000.0,
        entry_time_ms=0,
        initial_sl=49_000.0,
        current_sl=49_000.0,
        tp1_price=51_000.0,
    )
    strat._native_open_trade = {"entry_quantity": 0.02}
    strat.native_trade_history = []  # on_stop logs len(native_trade_history)
    # _process_exit_inline's backtest stash path reads _sim and
    # _native_ledger_trade_pending_close; set them so the bare-strategy harness
    # mirrors the production defaults (sim=None native lane, no pending stash).
    strat._sim = None
    strat._native_ledger_trade_pending_close = None
    return strat


def test_tp1_partial_exit_submits_reduce_only_order():
    strat = _bare_strategy()
    factory = Mock()
    factory.market.return_value = SimpleNamespace(client_order_id="CID-TP1")

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = factory
        strat._submit_native_exit(
            ExitSignal(reason="take_profit_1", exit_price=50_500.0, close_pct=50.0),
            price=50_500.0,
            now_ms=1_000,
        )

    strat.close_all_positions.assert_not_called()
    kwargs = factory.market.call_args.kwargs
    assert kwargs["reduce_only"] is True
    assert str(kwargs["quantity"]).startswith("0.010")


def test_full_exit_uses_close_all_positions():
    strat = _bare_strategy()

    strat._submit_native_exit(
        ExitSignal(reason="stop_loss", exit_price=49_000.0, close_pct=100.0),
        price=49_000.0,
        now_ms=2_000,
    )

    strat.close_all_positions.assert_called_once()


def test_low_before_high_close_order_is_preserved_in_on_bar():
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._bar_type_5m = "5m"
    strat._bar_type_4h = "4h"
    strat._last_eval_ms = 0
    strat._sim = None
    strat._evaluate = Mock()
    strat._config = SimpleNamespace(
        registry=SimpleNamespace(
            get=lambda key: {
                "ohlcv_close": 50_000.0,
                "ohlcv_5m_low": 49_000.0,
                "ohlcv_5m_high": 51_000.0,
                "ohlcv_5m_close": 50_500.0,
            }.get(key)
        )
    )
    strat._current_position = object()
    seen = []

    def _check(price, _ts, skip_condition_exits=False):
        seen.append(price)
        return False

    strat._check_exit_at_price = _check
    # on_bar reads the exit-loop prices directly from the Bar event's own
    # low/high/close (the bar-event fidelity fix), NOT from the registry, so the
    # fake bar must carry them. Order asserted below is low -> high -> close.
    bar = SimpleNamespace(
        bar_type="5m",
        ts_event=5_000_000_000,
        low=49_000.0,
        high=51_000.0,
        close=50_500.0,
    )

    YAMLSignalStrategy.on_bar(strat, bar)

    assert seen == [49_000.0, 51_000.0, 50_500.0]


def test_on_stop_force_closes_native_open_position():
    strat = _bare_strategy()
    strat._sim = None
    strat._last_eval_ms = 5_000
    strat.signals = []

    YAMLSignalStrategy.on_stop(strat)

    strat.close_all_positions.assert_called_once_with("BTCUSDT-PERP.BINANCE")
    assert strat._pending_native_exit_reason == "end_of_data_force_close"


def test_on_stop_compat_force_close_uses_registry_price_when_sim_price_is_zero():
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._sim = SimpleNamespace(
        position_open=True,
        current_price=0.0,
        trade_history=[],
        force_close_all=Mock(),
    )
    strat._config = SimpleNamespace(
        registry=SimpleNamespace(get=lambda key: 68_419.8 if key == "ohlcv_close" else None)
    )
    strat._bridge = SimpleNamespace(get=lambda module, key: 68_419.8 if key == "ohlcv_close" else None)
    strat._last_eval_ms = 1_773_101_400_000
    strat._current_position = object()
    strat.signals = []

    YAMLSignalStrategy.on_stop(strat)

    strat._sim.force_close_all.assert_called_once_with(68_419.8, 1_773_101_400_000)
