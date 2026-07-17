"""P3 — the pending exit's `exit_client_order_id` stamp must never be poisoned
by a submit_order() failure.

Bug: both the initial-submit site (`_submit_native_exit`, close_pct<100
branch) and the retry site (`_resubmit_pending_partial_exit`) used to
re-stamp `pending["exit_client_order_id"]` to the NEW order's cid BEFORE
calling `self.submit_order(order)`. If `submit_order()` raised, the stamp
was left pointing at an order that never reached the venue (or whose fate is
unresolved) — a LATER retry's per-order lookup (`cache.order(ClientOrderId
(str(exit_cid)))`) then misses and silently degrades to the conservative
"exit_client_order_id not resolvable" WARNING fallback instead of resolving
the still-valid PRIOR order.

Fix: stamp `exit_client_order_id` ONLY AFTER `submit_order()` returns
successfully. The success path is bit-identical (the stamp still lands
before the method returns); only the failure path changes — the stamp is
left at its pre-call value instead of being poisoned.

Run via .venv-nautilus ONLY:
    ./.venv-nautilus/Scripts/python.exe -m pytest \\
        backend_nautilus/tests/test_p3_exit_cid_stamp_after_submit.py -v
"""
from __future__ import annotations

import pytest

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


def _open_position(direction: str = "LONG") -> OpenPosition:
    return OpenPosition(
        strategy_name="test_strategy",
        direction=direction,
        entry_price=100.0,
        entry_time_ms=1_000.0,
        initial_sl=95.0,
        current_sl=95.0,
        tp1_price=110.0,
        tp2_price=120.0,
        position_size_pct=100.0,
        convergence_score=80,
    )


class _FakeOrderFactory:
    def market(self, **kwargs) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(client_order_id="NEW-CID", **kwargs)


def _raising_submit_order(self, order) -> None:
    raise RuntimeError("venue unreachable")


def test_initial_submit_failure_does_not_poison_exit_cid_stamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_submit_native_exit` (close_pct<100 partial branch): if submit_order()
    raises, `_pending_native_exit["exit_client_order_id"]` must stay at its
    pre-call value (None on a fresh partial exit), never the new order's cid."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._sim = None
    strategy._current_position = _open_position("LONG")
    strategy._native_open_trade = {"entry_quantity": 2.0, "remaining_quantity": 2.0}
    monkeypatch.setattr(
        YAMLSignalStrategy, "order_factory", property(lambda self: _FakeOrderFactory()), raising=False
    )
    monkeypatch.setattr(YAMLSignalStrategy, "submit_order", _raising_submit_order, raising=True)

    exit_signal = ExitSignal(reason="take_profit_1", exit_price=110.0, close_pct=50.0)
    result = strategy._submit_native_exit(exit_signal, price=110.0, now_ms=2_000.0)

    assert result is False
    assert strategy._pending_native_exit is not None, "gate must be preserved even on submit failure"
    assert strategy._pending_native_exit["exit_client_order_id"] is None, (
        "a failed initial submit must NOT stamp exit_client_order_id to the "
        "never-submitted order's cid — got "
        f"{strategy._pending_native_exit['exit_client_order_id']!r}"
    )


def test_retry_submit_failure_does_not_poison_exit_cid_stamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_resubmit_pending_partial_exit`: if the RETRY's submit_order() raises,
    `pending["exit_client_order_id"]` must stay at the PRIOR (still-valid)
    order's cid, never be overwritten with the failed retry's cid."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position("LONG")
    strategy._native_open_trade = {
        "entry_quantity": 2.0,
        "remaining_quantity": 2.0,
    }
    strategy._pending_native_exit = {
        "reason": "take_profit_1",
        "intended_price": 100.0,
        "exit_price": 110.0,
        "intended_time": 1_000.0,
        "close_pct": 50.0,
        "direction": "LONG",
        "quantity": 1.0,
        "exit_client_order_id": "PRIOR-CID",
    }
    monkeypatch.setattr(YAMLSignalStrategy, "cache", property(lambda self: None), raising=False)
    monkeypatch.setattr(
        YAMLSignalStrategy, "order_factory", property(lambda self: _FakeOrderFactory()), raising=False
    )
    monkeypatch.setattr(YAMLSignalStrategy, "submit_order", _raising_submit_order, raising=True)

    strategy._resubmit_pending_partial_exit("rejected", "REDUCE_ONLY_REJECT")

    assert strategy._pending_native_exit["exit_client_order_id"] == "PRIOR-CID", (
        "a failed retry submit must NOT overwrite exit_client_order_id with "
        "the never-submitted retry order's cid — got "
        f"{strategy._pending_native_exit['exit_client_order_id']!r}"
    )


def test_initial_submit_success_still_stamps_exit_cid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Determinism guard: the untouched success path still stamps
    exit_client_order_id to the newly-submitted order's cid, bit-identical
    to pre-fix behavior (only the FAILURE path changed)."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._sim = None
    strategy._current_position = _open_position("LONG")
    strategy._native_open_trade = {"entry_quantity": 2.0, "remaining_quantity": 2.0}
    monkeypatch.setattr(
        YAMLSignalStrategy, "order_factory", property(lambda self: _FakeOrderFactory()), raising=False
    )
    submitted: list = []
    monkeypatch.setattr(
        YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True
    )

    exit_signal = ExitSignal(reason="take_profit_1", exit_price=110.0, close_pct=50.0)
    result = strategy._submit_native_exit(exit_signal, price=110.0, now_ms=2_000.0)

    assert result is True
    assert len(submitted) == 1
    assert strategy._pending_native_exit["exit_client_order_id"] == "NEW-CID"
