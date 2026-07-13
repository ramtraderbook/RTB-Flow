"""FIX E — overfill-flatten failure must fail-CLOSED (halt new entries).

When the defensive overfill-flatten in ``_guard_bracket_overfill_flip`` cannot be
built or submitted, a naked REVERSE position is left open. Previously the guard
only logged CRITICAL and returned, so the next signal could open a fresh position
on top of the fabricated reverse (compounding an invented PnL — a fidelity
violation). The guard now sets a halt flag that blocks any new entry submission.

Only reachable in backtest under a LatencyModel (real Binance caps reduce-only).
Deterministic — no wall-clock.
"""
from __future__ import annotations

import pytest

from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.identifiers import InstrumentId

import backend_nautilus.signals.yaml_signal_strategy as strategy_mod
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.models import Signal, SignalType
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


class _Portfolio:
    """net_position returns a REVERSE (net > 0 after a BUY exit closed a SHORT)."""

    def net_position(self, instrument_id):
        return 0.5  # naked reverse LONG left by an overfilling BUY exit


def _entry_signal() -> Signal:
    return Signal(
        type=SignalType.LONG, strategy_name="s", timestamp=1_000.0,
        price=100.0, convergence_score=80, market_mode="trend", evaluation=None,
    )


def _drive_guard_with_failure(strategy, monkeypatch, mode: str) -> None:
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._native_bracket_exits = True
    strategy._native_overfill_flatten_in_flight = False
    monkeypatch.setattr(YAMLSignalStrategy, "portfolio",
                        property(lambda self: _Portfolio()), raising=False)
    strategy._native_open_trade = {"exit_fill_quantity": 0.5}
    monkeypatch.setattr(strategy, "_safe_native_quantity", lambda q: q)
    monkeypatch.setattr(strategy, "_record_submitted_client_order_id", lambda o: None)

    if mode == "build":
        def bad_market(**kwargs):
            raise RuntimeError("order build failed")
        monkeypatch.setattr(
            YAMLSignalStrategy, "order_factory",
            property(lambda self: type("F", (), {"market": staticmethod(bad_market)})()),
            raising=False,
        )
    else:  # submit
        class _OK:
            client_order_id = "cid-1"
        monkeypatch.setattr(
            YAMLSignalStrategy, "order_factory",
            property(lambda self: type("F", (), {"market": staticmethod(lambda **k: _OK())})()),
            raising=False,
        )
        monkeypatch.setattr(
            YAMLSignalStrategy, "submit_order",
            lambda self, order: (_ for _ in ()).throw(RuntimeError("submit failed")),
            raising=True,
        )

    # a BUY exit fill that overfilled a SHORT → net > 0 reverse
    strategy._guard_bracket_overfill_flip({"order_side": OrderSide.BUY.value})


@pytest.mark.parametrize("mode", ["build", "submit"])
def test_overfill_flatten_failure_halts_and_refuses_entry(mode, monkeypatch):
    strategy = _build_strategy()
    assert strategy._native_overfill_unrecovered is False

    _drive_guard_with_failure(strategy, monkeypatch, mode)

    # halt flag set → strategy is fail-closed
    assert strategy._native_overfill_unrecovered is True, (
        f"{mode}-fail must set the fail-closed halt flag"
    )

    # a subsequent entry attempt is refused (returns False, no order submitted)
    submitted: list = []
    monkeypatch.setattr(YAMLSignalStrategy, "submit_order",
                        lambda self, order: submitted.append(order), raising=True)
    result = strategy._submit_native_entry(_entry_signal(), price=100.0, now_ms=2_000.0)
    assert result is False, "entry must be refused while overfill is unrecovered"
    assert submitted == [], "no entry order may be submitted while halted"
    assert strategy._current_position is None
