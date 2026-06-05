"""Unit tests for NautilusRunResult extraction from native event ledger."""

from __future__ import annotations

from types import SimpleNamespace

from backend_nautilus.backtest.engine_runner import _result_from_strategy


def test_result_from_strategy_uses_native_event_ledger_when_sim_is_absent() -> None:
    strategy = SimpleNamespace(
        _sim=None,
        signals=["s1"],
        native_trade_history=[{"id": 1, "realized_pnl": 7.0}],
        _native_ledger=SimpleNamespace(
            equity_snapshots=[{"timestamp": 1, "equity": 1_007.0, "drawdown_pct": 0.0}]
        ),
    )

    result = _result_from_strategy(strategy, initial_capital=1_000.0)

    assert result.trade_history == [{"id": 1, "realized_pnl": 7.0}]
    assert result.signals == ["s1"]
    assert result.equity_curve == [{"timestamp": 1, "equity": 1_007.0, "drawdown_pct": 0.0}]
    assert result.final_capital == 1_007.0
