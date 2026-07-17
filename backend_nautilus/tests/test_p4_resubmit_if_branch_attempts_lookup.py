"""P4 — the `qty_value <= 0.0` fallback branch of `_resubmit_pending_partial_exit`
must ALSO attempt the exact per-order lookup via `exit_client_order_id` before
degrading to the imprecise `live_remaining * close_pct/100` recompute.

Bug: BOTH creation sites (`_submit_native_exit`'s initial-submit branch and
`on_order_filled`'s bracket-fill branch) stamp `exit_client_order_id`
UNCONDITIONALLY, even when the creation-time `quantity` lookup itself came
back None/<=0 (e.g. the bracket-fill site's own `cache.order()` lookup
missed at creation time). The old `qty_value <= 0.0` branch recomputed
`live_remaining * close_pct/100` WITHOUT ever attempting the
`exit_client_order_id` lookup — so it could not discount a partial fill of
THIS SAME leg that already landed, over-closing by that amount.

Fix: attempt the per-order lookup FIRST (unconditionally), and only fall
back to the close_pct recompute when that lookup genuinely misses (no
cache/kernel context, or the order id is not resolvable).

Run via .venv-nautilus ONLY:
    ./.venv-nautilus/Scripts/python.exe -m pytest \\
        backend_nautilus/tests/test_p4_resubmit_if_branch_attempts_lookup.py -v
"""
from __future__ import annotations

import pytest

from nautilus_trader.model.identifiers import ClientOrderId, InstrumentId

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.exit_manager import OpenPosition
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


class _FakeOrder:
    def __init__(self, cid: str, quantity: float, filled_qty: float = 0.0) -> None:
        self.client_order_id = cid
        self.quantity = quantity
        self.filled_qty = filled_qty


class _FakeCache:
    """Enforces the REAL Cache.order() contract (Cython-typed
    `cpdef Order order(self, ClientOrderId client_order_id)`, cache.pyx:4632)."""

    def __init__(self, orders: dict[str, "_FakeOrder"]) -> None:
        self._orders = orders

    def order(self, cid):
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Cache.order() requires a ClientOrderId, got {type(cid).__name__} ({cid!r})"
            )
        return self._orders.get(str(cid))


def test_unresolvable_original_intent_still_uses_precise_lookup_when_leg_order_resolvable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pending['quantity'] is None (the creation-time lookup missed), but
    exit_client_order_id IS stamped and resolvable in the cache with a
    partial fill of 0.4 already landed (leg intent 1.0, filled 0.4). The
    retry must send 0.6 (the exact per-order remainder), NOT 0.8
    (live_remaining=1.6 * close_pct=50% — the imprecise recompute that
    ignores this leg's own 0.4 partial fill)."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position("LONG")
    strategy._native_open_trade = {
        "entry_quantity": 2.0,
        "exit_fill_quantity": 0.4,
        "remaining_quantity": 1.6,
    }
    strategy._pending_native_exit = {
        "reason": "take_profit_1",
        "close_pct": 50.0,
        "source": "bracket_fill",
        "intended_price": 110.0,
        "exit_price": 110.0,
        "quantity": None,  # creation-time lookup missed
        "exit_client_order_id": "TP1-CID",  # but the id was still stamped
        "intended_time": 1_000.0,
    }
    fake_cache = _FakeCache({"TP1-CID": _FakeOrder("TP1-CID", quantity=1.0, filled_qty=0.4)})
    monkeypatch.setattr(YAMLSignalStrategy, "cache", property(lambda self: fake_cache), raising=False)

    class _FakeOrderFactory:
        def market(self, **kwargs) -> object:
            from types import SimpleNamespace

            return SimpleNamespace(client_order_id="RETRY-CID", **kwargs)

    monkeypatch.setattr(
        YAMLSignalStrategy, "order_factory", property(lambda self: _FakeOrderFactory()), raising=False
    )
    submitted: list = []
    monkeypatch.setattr(
        YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True
    )

    strategy._resubmit_pending_partial_exit("rejected", "REDUCE_ONLY_REJECT")

    assert len(submitted) == 1
    assert str(submitted[0].quantity) == "0.600", (
        "expected 0.6 (1.0 leg order intent - 0.4 order.filled_qty of THIS leg), "
        f"got {submitted[0].quantity} — the IF-branch must attempt the "
        "per-order lookup before falling back to the imprecise "
        "live_remaining*close_pct/100 recompute"
    )


def test_unresolvable_original_intent_and_unresolvable_leg_order_still_recomputes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Control (unchanged behavior): when BOTH the original intent AND the
    leg's own order are unresolvable (no cache/kernel context), the
    recompute fallback (`live_remaining * close_pct/100`) still fires."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position("LONG")
    strategy._native_open_trade = {
        "entry_quantity": 2.0,
        "remaining_quantity": 2.0,
    }
    strategy._pending_native_exit = {
        "reason": "take_profit_1",
        "close_pct": 50.0,
        "source": "bracket_fill",
        "intended_price": 110.0,
        "exit_price": 110.0,
        "intended_time": 1_000.0,
        # No "quantity" and no "exit_client_order_id" key at all.
    }

    class _FakeOrderFactory:
        def market(self, **kwargs) -> object:
            from types import SimpleNamespace

            return SimpleNamespace(client_order_id="RETRY-CID", **kwargs)

    monkeypatch.setattr(
        YAMLSignalStrategy, "order_factory", property(lambda self: _FakeOrderFactory()), raising=False
    )
    submitted: list = []
    monkeypatch.setattr(
        YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True
    )

    strategy._resubmit_pending_partial_exit("rejected", "REDUCE_ONLY_REJECT")

    assert len(submitted) == 1
    assert str(submitted[0].quantity) == "1.000"
