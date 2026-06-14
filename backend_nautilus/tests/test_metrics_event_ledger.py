"""Tests for metrics calculated from Nautilus-native event ledger trades."""

from __future__ import annotations

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.models import Signal, SignalType
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


def _build_strategy(initial_capital: float = 1_000.0, leverage: int = 5) -> YAMLSignalStrategy:
    """Kernel-free strategy builder (mirrors test_native_order_creation._build_strategy)."""
    cfg = BacktestConfig(strategy_file="", initial_capital=initial_capital, leverage=leverage)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def test_calculate_from_event_ledger_matches_calculate_for_same_trade_values() -> None:
    trades = [
        {
            "realized_pnl": 12.0,
            "pnl_net": 12.0,
            "entry_fee": 0.4,
            "exit_fee": 0.5,
            "convergence_score": 3,
            "market_mode": "RANGE",
            "exit_reason": "take_profit",
            "duration_seconds": 120,
        },
        {
            "realized_pnl": -5.0,
            "pnl_net": -5.0,
            "entry_fee": 0.3,
            "exit_fee": 0.3,
            "convergence_score": 2,
            "market_mode": "RANGE",
            "exit_reason": "stop_loss",
            "duration_seconds": 60,
        },
    ]
    equity_curve = [
        {"timestamp": 1, "equity": 1_012.0, "peak": 1_012.0, "drawdown_pct": 0.0},
        {"timestamp": 2, "equity": 1_007.0, "peak": 1_012.0, "drawdown_pct": -0.4940711462},
    ]

    native_metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades,
        initial_capital=1_000.0,
        equity_curve=equity_curve,
    )
    proxy_metrics = BacktestMetrics.calculate(
        trades=[BacktestMetrics.event_ledger_trade_proxy(t) for t in trades],
        initial_capital=1_000.0,
        equity_curve=equity_curve,
    )

    assert native_metrics["_source"] == "event_ledger"
    for key, expected in proxy_metrics.items():
        assert native_metrics[key] == expected


def test_calculate_from_event_ledger_empty_marks_source() -> None:
    metrics = BacktestMetrics.calculate_from_event_ledger([], 1_000.0, [])

    assert metrics["_source"] == "event_ledger"
    assert metrics["total_trades"] == 0
    assert metrics["final_capital"] == 1_000.0


def test_max_drawdown_abs_uses_peak_at_worst_point_not_global_peak() -> None:
    """Regression (judgment-day R2): max_drawdown_abs must use the running peak AT
    the worst-% drawdown point (peak - equity there), NOT the all-time-high peak.
    Here the worst % drawdown (-30%) happens at $700 from a $1000 peak, BEFORE the
    equity climbs to a new $2000 high. Correct $ drawdown = 1000-700 = 300; the old
    global-peak form would wrongly report 2000*0.30 = 600.
    """
    trades = [
        {"realized_pnl": 1000.0, "pnl_net": 1000.0, "entry_fee": 0.0, "exit_fee": 0.0,
         "convergence_score": 3, "market_mode": "RANGE", "exit_reason": "tp", "duration_seconds": 60},
    ]
    equity_curve = [
        {"timestamp": 1, "equity": 1000.0, "peak": 1000.0, "drawdown_pct": 0.0},
        {"timestamp": 2, "equity": 700.0, "peak": 1000.0, "drawdown_pct": -30.0},
        {"timestamp": 3, "equity": 2000.0, "peak": 2000.0, "drawdown_pct": 0.0},
    ]
    m = BacktestMetrics.calculate_from_event_ledger(
        trades=trades, initial_capital=1_000.0, equity_curve=equity_curve
    )
    assert m["max_drawdown_pct"] == 30.0
    assert m["max_drawdown_abs"] == 300.0


# ── TDD RED tests (tasks 1.1 & 1.2) ─────────────────────────────────────────


def test_sizing_shrinks_after_loss() -> None:
    """Sizing uses rolling equity; after a -200 loss on 1000 capital, qty shrinks ~20%.

    RED until _native_entry_quantity reads self._native_current_equity instead of
    cfg.initial_capital.
    """
    strat = _build_strategy(initial_capital=1_000.0, leverage=5)
    sig = Signal(
        type=SignalType.LONG,
        strategy_name="s",
        timestamp=0,
        price=50_000.0,
        position_size_pct=100.0,
    )

    qty_before = strat._native_entry_quantity(sig, 50_000.0)
    assert qty_before == pytest.approx(0.1)

    strat._record_native_equity_snapshot({"realized_pnl": -200.0, "ts_event": 1})

    qty_after = strat._native_entry_quantity(sig, 50_000.0)
    assert qty_after < qty_before
    assert qty_after == pytest.approx(qty_before * 0.8)


def test_pnl_gross_includes_fees() -> None:
    """pnl_gross = realized_pnl + entry_fee + exit_fee; pnl_net = realized_pnl only.

    RED until native_trades_for_metrics computes pnl_gross via the _native_float sum.
    None fees degrade gracefully so that pnl_gross == pnl_net when fees are absent.
    """
    strat = _build_strategy()

    # Trade with explicit fees: gross should be 10.0 + 0.4 + 0.5 = 10.9
    strat.native_trade_history.append(
        {
            "realized_pnl": 10.0,
            "entry_fee": 0.4,
            "exit_fee": 0.5,
            "entry_side": "BUY",
        }
    )
    # Trade with None fees: gross must equal net (no fee double-subtraction)
    strat.native_trade_history.append(
        {
            "realized_pnl": 5.0,
            "entry_fee": None,
            "exit_fee": None,
            "entry_side": "BUY",
        }
    )

    result = strat.native_trades_for_metrics()

    assert len(result) == 2
    assert result[0]["pnl_gross"] == pytest.approx(10.9)
    assert result[0]["pnl_net"] == 10.0
    # None fees must not produce a different gross value
    assert result[1]["pnl_gross"] == pytest.approx(result[1]["pnl_net"])


# ── FIX 1: zero/negative equity guard ───────────────────────────────────────


def test_zero_equity_skips_submit_and_releases_position_lock() -> None:
    """After equity is driven to 0 by losses, _submit_native_entry must NOT submit
    an order and must reset _current_position to None so future entries can proceed.

    Kernel-free: order_factory is patched at the class level via PropertyMock
    (mirrors the pattern in test_native_order_creation.py).
    """
    from types import SimpleNamespace
    from unittest.mock import Mock, PropertyMock, patch

    from backend_nautilus.signals.exit_manager import OpenPosition

    strat = _build_strategy(initial_capital=500.0, leverage=5)
    strat.submit_order = Mock()
    sig = Signal(
        type=SignalType.LONG,
        strategy_name="s",
        timestamp=0,
        price=50_000.0,
        position_size_pct=100.0,
    )

    # Drive equity to exactly 0 via a loss equal to initial capital.
    strat._record_native_equity_snapshot({"realized_pnl": -500.0, "ts_event": 1})
    assert strat._native_current_equity == pytest.approx(0.0)

    # Simulate the pre-assignment that happens in on_trade_signal (lines ~491-492):
    # _current_position is set BEFORE _submit_native_entry is called.
    strat._current_position = OpenPosition.from_signal(sig, exit_config=None)
    assert strat._current_position is not None  # lock is set

    factory_mock = Mock()
    with patch.object(
        YAMLSignalStrategy, "order_factory", new_callable=PropertyMock
    ) as of_mock:
        of_mock.return_value = factory_mock
        strat._submit_native_entry(sig, price=50_000.0, now_ms=0)

    factory_mock.market.assert_not_called()
    strat.submit_order.assert_not_called()
    # Lock must be released so next entry is not blocked.
    assert strat._current_position is None


def test_positive_equity_after_zero_allows_next_entry() -> None:
    """After equity recovers above 0, _native_entry_quantity returns a positive
    value and _submit_native_entry proceeds to build an order (kernel-free mock).
    """
    from types import SimpleNamespace
    from unittest.mock import Mock, PropertyMock, patch

    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    strat = _build_strategy(initial_capital=1_000.0, leverage=5)
    sig = Signal(
        type=SignalType.LONG,
        strategy_name="s",
        timestamp=0,
        price=50_000.0,
        position_size_pct=100.0,
    )

    # Drive equity to 0, then let a profitable trade bring it back.
    # NOTE: realized_pnl is CUMULATIVE per position; the rolling ledger applies the
    # delta and resets its baseline on each new position (on_position_opened). These
    # are two SEPARATE trades, so we reset the baseline between them — exactly what
    # the real lifecycle does — instead of feeding two raw values to one position.
    strat._record_native_equity_snapshot({"realized_pnl": -1_000.0, "ts_event": 1})
    assert strat._native_current_equity == pytest.approx(0.0)
    strat._native_last_realized_pnl = 0.0  # new position opens → baseline reset
    strat._record_native_equity_snapshot({"realized_pnl": 200.0, "ts_event": 2})
    assert strat._native_current_equity == pytest.approx(200.0)

    qty = strat._native_entry_quantity(sig, 50_000.0)
    assert qty > 0.0

    # _submit_native_entry should call order_factory.market and submit_order.
    fake_order = SimpleNamespace(client_order_id="CID-RECOVERY")
    factory_mock = Mock()
    factory_mock.market.return_value = fake_order
    strat.submit_order = Mock()
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"

    with patch.object(
        YAMLSignalStrategy, "order_factory", new_callable=PropertyMock
    ) as of_mock:
        of_mock.return_value = factory_mock
        strat._submit_native_entry(sig, price=50_000.0, now_ms=0)

    factory_mock.market.assert_called_once()
    strat.submit_order.assert_called_once_with(fake_order)
