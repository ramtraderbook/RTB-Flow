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


class TestMoneyStringRegression:
    """Regression: Money-string pnl/fee values must not silently zero trade_history.

    Before FIX 1a, _event_value() stored Money objects as str("94.445 USDT") because
    Money has __float__ but the code fell through to str().  Before FIX 1b,
    native_trades_for_metrics() passed those strings as-is into pnl_net/entry_fee/exit_fee.
    float("94.445 USDT") in _native_trade_to_snapshot() then raised ValueError, which
    was silently caught → trade_history=[].
    """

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

    def test_event_value_returns_float_for_money_like_object(self) -> None:
        """_event_value() must prefer float(value) over str(value) for Money-like objects.

        Money has __float__ but no .value.  Before FIX 1a, _event_value() called str()
        producing "94.445 USDT".  After FIX 1a it calls float() first → returns 94.445.
        This test would FAIL before FIX 1a (result would be a string, not a float).
        """
        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        class _MockMoney:
            """Minimal stand-in for nautilus_trader.core.rust.model.Money."""
            def __float__(self) -> float:
                return 94.445

            def __str__(self) -> str:
                return "94.445 USDT"

        event = SimpleNamespace(realized_pnl=_MockMoney())
        result = YAMLSignalStrategy._event_value(event, "realized_pnl")

        assert isinstance(result, float), (
            f"_event_value() must return float for Money-like objects; got {type(result)}: {result!r}"
        )
        assert result == pytest.approx(94.445, rel=1e-6)

    def test_native_trades_for_metrics_converts_money_strings(self) -> None:
        """native_trades_for_metrics() must convert Money-string pnl/fee fields via _native_float().

        This test calls the REAL YAMLSignalStrategy.native_trades_for_metrics() (not a
        local copy) with native_trade_history entries whose realized_pnl/entry_fee/exit_fee
        are Money-strings (e.g. "94.445 USDT").

        It FAILS if the _native_float() wrapping at yaml_signal_strategy.py:345-347 is
        removed: without it, pnl_net stays as the raw string "94.445 USDT", which causes
        float("94.445 USDT") in _native_trade_to_snapshot() to raise ValueError → the
        try/except at the publisher level catches it and silently sets all_trades = [].
        """
        from types import SimpleNamespace as _NS

        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        # Build a minimal fake "self" for native_trades_for_metrics().
        # All helpers called inside the method are @staticmethod on YAMLSignalStrategy —
        # attach them directly so the unbound call resolves them correctly.
        fake_self = _NS(
            native_trade_history=[
                {
                    "id": 2,
                    "strategy_name": "test_paper",
                    "entry_side": "BUY",
                    "entry_time": 1_700_000_000_000_000_000,
                    "exit_time": 1_700_000_100_000_000_000,
                    "entry_price": 50_000.0,
                    "entry_intended_price": 50_000.0,
                    "exit_price": 51_000.0,
                    "exit_intended_price": 51_000.0,
                    # Money-string shape — exactly what _event_value() produced before FIX 1a:
                    "realized_pnl": "94.445 USDT",
                    "entry_fee": "0.0275 USDT",
                    "exit_fee": "0.028050 USDT",
                    "exit_reason": "tp1",
                    "status": "closed",
                    "source": "native",
                    "position_id": "P-1",
                    "entry_client_order_id": "C-1",
                }
            ],
            _native_float=YAMLSignalStrategy._native_float,
            _native_direction_from_side=YAMLSignalStrategy._native_direction_from_side,
            _native_price_delta=YAMLSignalStrategy._native_price_delta,
            _native_position_size_usdt=YAMLSignalStrategy._native_position_size_usdt,
        )

        # Call the REAL method — this exercises lines 345-347 in yaml_signal_strategy.py.
        trades = YAMLSignalStrategy.native_trades_for_metrics(fake_self)

        assert len(trades) == 1, f"Expected 1 trade from native_trades_for_metrics(), got {len(trades)}"
        trade = trades[0]

        # pnl_net / entry_fee / exit_fee must be float, not the raw Money-string.
        assert isinstance(trade["pnl_net"], float), (
            f"pnl_net must be float; got {type(trade['pnl_net'])!r}: {trade['pnl_net']!r} "
            f"— FIX 1b _native_float() wrapping may have been reverted"
        )
        assert trade["pnl_net"] == pytest.approx(94.445, rel=1e-4), (
            f"pnl_net: expected ~94.445, got {trade['pnl_net']}"
        )
        assert trade["entry_fee"] == pytest.approx(0.0275, rel=1e-4)
        assert trade["exit_fee"] == pytest.approx(0.028050, rel=1e-4)

        # Feed through the publisher snapshot pipeline to verify the full chain:
        # numeric trades from native_trades_for_metrics() must survive
        # _native_trade_to_snapshot() without triggering the ValueError guard.
        strategy = _make_mock_strategy(trades=trades, native_equity=10_094.445)
        publisher = self._make_publisher(strategy, initial_capital=10_000.0)
        snapshot = publisher._build_snapshot()

        assert len(snapshot["trade_history"]) == 1, (
            "trade_history must not be empty — publisher rejected the numeric trades from "
            "native_trades_for_metrics()"
        )
        assert snapshot["trade_history"][0]["pnl_net"] == pytest.approx(94.445, rel=1e-4)
