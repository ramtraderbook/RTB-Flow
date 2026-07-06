"""Regression: EOD synthetic close must write exit_time in the SAME unit as entry_time.

Root cause: ``_force_close_native_end_of_data_if_backtest`` (yaml_signal_strategy.py)
sourced the synthetic close's ``exit_time`` from ``_last_bar_close_ms``
(milliseconds, set in ``on_bar`` from ``bar.ts_event // 1_000_000``), while
``entry_time`` for every native trade is a raw Nautilus ``ts_event``
(nanoseconds, from ``fill.get("ts_event")``). The exporter
``native_trades_for_metrics`` computes ``duration = (exit_time - entry_time) /
1_000_000_000`` assuming BOTH are nanoseconds, so the EOD row's
``duration_seconds`` came out hugely negative (~-1.7e9) — a real entry_time in
ns is numerically far larger than a ms exit_time.

Fix: multiply the ms-sourced exit_time by 1_000_000 before writing it into the
ledger row, so it's consistent with entry_time (ns) and the exporter's /1e9.
The EOD row remains excluded from PnL/win-rate stats (pnl_net stays None) —
this fix only hardens the auditable trades.json duration field.
"""
from __future__ import annotations

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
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
            live_mode=False,
        )
    )


def test_eod_synthetic_close_exit_time_is_nanoseconds_like_entry_time() -> None:
    """entry_time is ns (real fixture value: 1_749_526_200_000_000_000). After the
    synthetic EOD close, exit_time must ALSO be ns-scaled so the exported
    duration_seconds is a small positive number (~ a few minutes), not a huge
    negative one caused by comparing ns entry_time against an un-scaled ms
    exit_time.
    """
    strategy = _build_strategy()

    entry_time_ns = 1_749_526_200_000_000_000  # real fixture value (2026-06-10 aggTrades)
    seed_trade = {
        "id": 1,
        "strategy_name": "unit_test",
        "entry_time": entry_time_ns,
        "entry_price": 85_000.0,
        "entry_quantity": 0.029,
        "entry_fee": 1.36,
        "entry_side": "BUY",
        "convergence_score": 3,
        "market_mode": "TRENDING_BULLISH",
        "status": "OPEN",
        "source": "unit_test_seed",
    }
    strategy.native_trade_history.append(seed_trade)
    strategy._native_open_trade = seed_trade

    # 5 minutes (300s) after entry, in ms — mirrors on_bar's `_last_bar_close_ms`.
    strategy._last_bar_close_price = 85_200.0
    strategy._last_bar_close_ms = (entry_time_ns // 1_000_000) + 300_000

    result = strategy._force_close_native_end_of_data_if_backtest()
    assert result is True

    exported = strategy.native_trades_for_metrics()
    assert len(exported) == 1
    duration = exported[0]["duration_seconds"]

    assert duration is not None
    assert duration > 0, (
        f"EOD synthetic close duration_seconds must be positive, got {duration} "
        f"(unit-mismatch bug: exit_time written in ms while entry_time is ns "
        f"produces a huge negative duration)"
    )
    assert duration == 300.0, (
        f"Expected ~300s (5 minutes) hold, got {duration}"
    )
