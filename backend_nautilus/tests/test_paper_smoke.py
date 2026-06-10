"""Smoke test: _PublisherThread._build_snapshot() reads native ledger when _sim is None.

ADR-004 regression net — verifies that the _PublisherThread migration (Phase 2)
correctly sources capital/trade_history/rolling_metrics from the native ledger
instead of TradeSimulator._sim when execution_mode='nautilus_trade_fill'.

RED before Phase 2 implementation (snapshot still reads sim.capital → exception or
stale default when _sim is None). GREEN after Phase 2 migration.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_paper_smoke.py -v
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# Resolve project root so backend_nautilus is importable regardless of cwd.
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Import _PublisherThread from the live entry-point module.
from scripts.run_live_nautilus import _PublisherThread  # noqa: E402


def _make_mock_strategy(
    *,
    sim_none: bool = True,
    initial_capital: float = 10_000.0,
    native_equity: float = 10_300.0,
    trades: list | None = None,
) -> Any:
    """Build a minimal strategy-like namespace for _build_snapshot() tests."""
    if trades is None:
        trades = [
            {
                "id": 1,
                "strategy_name": "test_paper",
                "direction": "LONG",
                "entry_time": 1_700_000_000_000_000_000,
                "exit_time": 1_700_000_100_000_000_000,
                "entry_price": 50_000.0,
                "entry_intended_price": 50_000.0,
                "exit_price": 51_000.0,
                "exit_intended_price": 51_000.0,
                "entry_fee": 2.75,
                "exit_fee": 2.805,
                "exit_reason": "tp1",
                "pnl_gross": 100.0,
                "pnl_net": 94.445,
                "pnl_pct": 0.944,
                "duration_seconds": 100.0,
                "max_favorable": 80.0,
                "max_adverse": -20.0,
                "convergence_score": 3,
                "market_mode": "TRENDING_BULLISH",
                "position_size_usdt": 250.0,
                "leverage": 5,
                "capital_at_entry": 10_000.0,
                "is_partial": False,
            }
        ]

    def _native_trades_for_metrics():
        return list(trades)

    strategy = SimpleNamespace(
        _sim=None if sim_none else SimpleNamespace(
            capital=initial_capital,
            trade_history=[],
        ),
        _native_current_equity=native_equity,
        native_trade_history=list(trades),
        native_trades_for_metrics=_native_trades_for_metrics,
        _current_position=None,
        signals=[],
    )
    return strategy


def _make_args(testnet: bool = False, strategy: str = "test_paper") -> argparse.Namespace:
    ns = argparse.Namespace()
    ns.strategy = strategy
    ns.testnet = testnet
    return ns


class TestPublisherSnapshotNativePath:
    """_build_snapshot() reads from native ledger when strategy._sim is None."""

    def _make_publisher(self, strategy, initial_capital: float = 10_000.0) -> _PublisherThread:
        from unittest.mock import MagicMock

        registry = MagicMock()
        registry.get.return_value = None
        args = _make_args()
        return _PublisherThread(
            strategy=strategy,
            registry=registry,
            args=args,
            start_ts=time.time(),
            initial_capital=initial_capital,
        )

    def test_capital_sourced_from_native_equity_when_sim_is_none(self) -> None:
        """capital in snapshot must equal _native_current_equity when _sim is None."""
        initial = 10_000.0
        native_equity = 10_300.0
        strategy = _make_mock_strategy(sim_none=True, native_equity=native_equity)
        publisher = self._make_publisher(strategy, initial_capital=initial)

        snapshot = publisher._build_snapshot()

        assert snapshot["capital"] == pytest.approx(native_equity, rel=1e-6), (
            f"Expected capital={native_equity} from native ledger, got {snapshot['capital']}"
        )

    def test_trade_history_sourced_from_native_ledger_when_sim_is_none(self) -> None:
        """trade_history must be non-empty and sourced from native_trades_for_metrics()."""
        strategy = _make_mock_strategy(sim_none=True, native_equity=10_300.0)
        publisher = self._make_publisher(strategy, initial_capital=10_000.0)

        snapshot = publisher._build_snapshot()

        assert len(snapshot["trade_history"]) == 1, (
            f"Expected 1 trade from native ledger, got {len(snapshot['trade_history'])}"
        )
        trade = snapshot["trade_history"][0]
        assert trade["pnl_net"] == pytest.approx(94.445, rel=1e-4)
        assert trade["direction"] == "LONG"
        assert trade["entry_price"] == pytest.approx(50_000.0)

    def test_rolling_metrics_populated_from_native_trades(self) -> None:
        """rolling_metrics must be computed from native trade_history (dict path)."""
        strategy = _make_mock_strategy(sim_none=True, native_equity=10_300.0)
        publisher = self._make_publisher(strategy, initial_capital=10_000.0)

        snapshot = publisher._build_snapshot()

        metrics = snapshot["rolling_metrics"]
        assert metrics["win_rate"] == pytest.approx(100.0)   # 1 winner / 1 trade
        # no losers → gross_loss=0 → profit_factor=0.0 by design (undefined case)
        assert metrics["profit_factor"] >= 0.0
        assert metrics["avg_duration_s"] == pytest.approx(100.0)

    def test_pnl_total_reflects_native_equity(self) -> None:
        """pnl_total must equal native_equity - initial_capital."""
        initial = 10_000.0
        native = 10_300.0
        strategy = _make_mock_strategy(sim_none=True, native_equity=native)
        publisher = self._make_publisher(strategy, initial_capital=initial)

        snapshot = publisher._build_snapshot()

        assert snapshot["pnl_total"] == pytest.approx(native - initial, rel=1e-6)

    def test_signals_today_equals_native_trade_count(self) -> None:
        """signals_today must count native trades, not sim trades."""
        strategy = _make_mock_strategy(sim_none=True, native_equity=10_300.0)
        publisher = self._make_publisher(strategy, initial_capital=10_000.0)

        snapshot = publisher._build_snapshot()

        assert snapshot["signals_today"] == 1

    def test_compat_path_unchanged_when_sim_exists(self) -> None:
        """Compat rollback: when _sim is NOT None, capital still comes from sim.capital."""
        sim_capital = 9_800.0
        strategy = _make_mock_strategy(sim_none=False, initial_capital=sim_capital)
        publisher = self._make_publisher(strategy, initial_capital=10_000.0)

        snapshot = publisher._build_snapshot()

        assert snapshot["capital"] == pytest.approx(sim_capital, rel=1e-6), (
            "Compat path broken: _sim.capital should still be used when _sim is not None"
        )
