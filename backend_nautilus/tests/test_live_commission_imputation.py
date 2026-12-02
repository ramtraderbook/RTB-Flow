"""Live fills without venue commission must be charged, not booked as free."""
from types import SimpleNamespace
from decimal import Decimal

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig


@pytest.mark.parametrize("commission", [0.0, None])
def test_live_missing_commission_is_charged(commission):
    cfg = BacktestConfig(strategy_file="", taker_fee=0.001, native_bracket_exits=False)
    strategy = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir="backend/signals/strategies", registry=RegistryAdapter(),
        backtest_config=cfg, execution_mode="nautilus_trade_fill", live_mode=True,
    ))
    fill = SimpleNamespace(ts_event=1, client_order_id="entry", order_id="order",
                           position_id="position", order_side="BUY", last_px=100.0,
                           last_qty=2.0, commission=commission, liquidity_side="TAKER")
    strategy.on_order_filled(fill)
    assert strategy._native_open_trade["entry_fee"] == pytest.approx(0.2)
    assert strategy._native_open_trade["commission_imputed"] is True


def _strategy():
    cfg = BacktestConfig(strategy_file="", taker_fee=0.001, native_bracket_exits=False)
    return YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir="backend/signals/strategies", registry=RegistryAdapter(),
        backtest_config=cfg, execution_mode="nautilus_trade_fill", live_mode=True,
    ))


def _fill(side, qty, price, commission, cid, liquidity="TAKER"):
    return SimpleNamespace(ts_event=1, client_order_id=cid, order_id=cid,
                           position_id="position", order_side=side, last_px=price,
                           last_qty=qty, commission=commission, liquidity_side=liquidity)


def test_instrument_rate_takes_precedence_and_warns_once(caplog):
    class Strategy(YAMLSignalStrategy):
        @property
        def cache(self):
            return SimpleNamespace(instrument=lambda _: SimpleNamespace(
                maker_fee=Decimal("0.004"), taker_fee=Decimal("0.005")))

    cfg = BacktestConfig(strategy_file="", taker_fee=0.001, native_bracket_exits=False)
    strategy = Strategy(YAMLSignalStrategyConfig(
        strategies_dir="backend/signals/strategies", registry=RegistryAdapter(),
        backtest_config=cfg, execution_mode="nautilus_trade_fill", live_mode=True))
    strategy.on_order_filled(_fill("BUY", 1, 100, 0, "entry", "MAKER"))
    strategy.on_order_filled(_fill("BUY", 1, 100, None, "entry", "TAKER"))
    assert strategy._native_open_trade["entry_fee"] == pytest.approx(0.9)
    assert sum("missing or zero fill commission" in r.message for r in caplog.records) == 1
    assert strategy.native_trades_for_metrics()[0]["commission_imputed"] is True


def test_backtest_zero_commission_remains_unchanged():
    strategy = _strategy()
    strategy._config.live_mode = False
    strategy.on_order_filled(_fill("BUY", 2, 100, 0, "entry"))
    assert strategy._native_open_trade["entry_fee"] == 0
    assert "commission_imputed" not in strategy._native_open_trade


def test_runner_forwards_live_fee_fallbacks():
    from backend_nautilus.live.config import LiveConfig
    from scripts.run_live_nautilus import _configure_live_commission_fees

    strategy = _strategy()
    _configure_live_commission_fees(strategy, LiveConfig(paper_fee_rate=0.003, paper_maker_fee_rate=0.002))
    strategy.on_order_filled(_fill("BUY", 2, 100, None, "entry", "MAKER"))
    assert strategy._native_open_trade["entry_fee"] == pytest.approx(0.4)
    assert strategy._config.live_taker_fee == 0.003


def test_maker_fallback_and_real_commission():
    strategy = _strategy()
    strategy._config.live_maker_fee = 0.0002
    strategy.on_order_filled(_fill("BUY", 2, 100, 0, "entry", "MAKER"))
    assert strategy._native_open_trade["entry_fee"] == pytest.approx(0.04)
    other = _strategy()
    other.on_order_filled(_fill("BUY", 2, 100, 0.13, "entry"))
    assert other._native_open_trade["entry_fee"] == pytest.approx(0.13)
    assert not other._native_open_trade.get("commission_imputed", False)


@pytest.mark.parametrize("imputed", [True, False])
def test_partial_and_terminal_fees_booked_once(imputed):
    strategy = _strategy()
    initial_equity = strategy._native_current_equity
    strategy.on_order_filled(_fill("BUY", 2, 100, 0 if imputed else 0.2, "entry"))
    strategy._pending_native_exit_reason = "take_profit_1"
    strategy._pending_native_exit = {"reason": "take_profit_1", "close_pct": 50}
    strategy.on_order_filled(_fill("SELL", 1, 110, 0 if imputed else 0.11, "tp"))
    strategy.on_position_changed(SimpleNamespace(position_id="position", quantity=1,
        realized_pnl=10 if imputed else 9.69, ts_event=2, avg_px_close=110))
    strategy._pending_native_exit_reason = "final"
    strategy._pending_native_exit = {"reason": "final", "close_pct": 100}
    strategy.on_order_filled(_fill("SELL", 1, 120, 0 if imputed else 0.12, "exit"))
    strategy.on_position_closed(SimpleNamespace(position_id="position", quantity=0,
        realized_pnl=30 if imputed else 29.57, ts_event=3, avg_px_close=120))
    closed = [t for t in strategy.native_trade_history if t["status"] == "CLOSED"]
    assert len(closed) == 2
    assert sum(t["realized_pnl"] for t in closed) == pytest.approx(29.57)
    assert strategy._native_current_equity == pytest.approx(initial_equity + 29.57)
