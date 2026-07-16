"""Regression: partial-exit RETRY must discount THIS leg's own fills and clamp
to the live remaining exposure — never resubmit the full original intent.

Bug (JD PROMPT B R2 follow-up, F4 was left incomplete — mem #2664):
``_resubmit_pending_partial_exit`` reused ``pending["quantity"]`` (the
ORIGINAL leg intent, stamped once at ``_submit_native_exit`` submit time)
verbatim whenever it was already positive — the LIVE-remaining fallback in
that method was only reachable when ``quantity`` was missing/zero (the
bracket-fill pending-dict shape), which is a different code path. So a
default-mode (non-bracket) partial exit order that filled PARTIALLY and was
THEN rejected/canceled/expired re-sent the FULL original intent on retry,
over-closing the leg by exactly the amount already filled.
``reduce_only`` prevents flipping the position but does NOT prevent
over-closing the leg — this mis-sizes the close and contaminates PnL, which
is the whole point of the backtester (it promotes strategies to real money).

REDESIGN (JD final round, owner-approved — mem #2679): the original fix for
this file used a time-window baseline (``exit_fill_baseline`` +
row-cumulative ``exit_fill_quantity`` subtraction). That heuristic — and its
creation-site sibling in ``on_order_filled`` — is now REPLACED with the EXACT
per-order value Nautilus already tracks: ``order.quantity - order.filled_qty``
(both readonly on every real ``Order``, ``base.pxd:99-103``). This file's
``_pending_native_exit`` now stamps ``"exit_client_order_id"`` (the exit
order's own client_order_id, mirroring what ``_submit_native_exit`` stamps at
submit time) instead of ``"exit_fill_baseline"``, and a tightened
``_FakeCache`` (enforcing the real Cython-typed ``Cache.order(ClientOrderId)``
contract — a bare ``str`` must raise ``TypeError``, exactly like the real
dependency) stands in for the kernel cache so the retry's per-order lookup
resolves to a real value.

Repro encoded below: partial-exit intent 1.0 (close_pct=50% of a 2.0
position), 0.4 already filled for THIS leg (order.filled_qty=0.4 on the SAME
order), then rejected. Live remaining exposure is 1.6.
  - BUGGY retry sends: 1.0 (the untouched original intent)
  - CORRECT retry sends: 0.6 (1.0 order.quantity − 0.4 order.filled_qty),
    clamped to the 1.6 live remaining exposure (no-op here since 0.6 < 1.6)

MUST run under .venv-nautilus:
    ./.venv-nautilus/Scripts/python.exe -m pytest \\
        backend_nautilus/tests/test_native_partial_exit_resubmit_fill_aware.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this file
(under backend_nautilus/tests/) is NOT collected by a bare `pytest` run.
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


def _build_strategy(initial_capital: float = 1_000.0, leverage: int = 5) -> YAMLSignalStrategy:
    """Kernel-free strategy builder (mirrors test_native_exit_rejection._build_strategy)."""
    cfg = BacktestConfig(strategy_file="", initial_capital=initial_capital, leverage=leverage)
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


class _FakeRejectedEvent:
    def __init__(self, reason: str = "MARGIN_INSUFFICIENT") -> None:
        self.reason = reason


class _FakeOrderFactory:
    def __init__(self) -> None:
        self.orders: list[dict] = []

    def market(self, **kwargs) -> dict:
        self.orders.append(kwargs)
        return kwargs


class _FakeOrder:
    def __init__(self, cid: str, quantity: float, filled_qty: float = 0.0) -> None:
        self.client_order_id = cid
        self.quantity = quantity
        self.filled_qty = filled_qty


class _FakeCache:
    """Enforces the REAL ``Cache.order()`` contract (Cython-typed
    ``cpdef Order order(self, ClientOrderId client_order_id)``,
    ``cache.pyx:4632`` — a bare ``str`` raises ``TypeError`` there). MUST
    NEVER be more permissive than the real dependency (mem #2679: a
    str-coercing fake hid a production dead-code bug for two full JD
    rounds)."""

    def __init__(self, orders: dict[str, "_FakeOrder"]) -> None:
        self._orders = orders

    def order(self, cid):
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Cache.order() requires a ClientOrderId, got {type(cid).__name__} ({cid!r})"
            )
        return self._orders.get(str(cid))


def test_partial_fill_then_reject_resubmits_remainder_not_full_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Core repro: intent 1.0, 0.4 already filled of THIS leg (order.filled_qty
    on the SAME exit_client_order_id) -> retry sends 0.6."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position("LONG")
    # Live open trade AFTER the partial fill of this leg landed: 2.0 entered,
    # 0.4 already closed by THIS exit order's own partial fill, 1.6 remains
    # open (mirrors what on_order_filled/_record_native_partial_close's
    # early-return "more slices expected" branch stamps in production).
    strategy._native_open_trade = {
        "entry_quantity": 2.0,
        "exit_fill_quantity": 0.4,
        "remaining_quantity": 1.6,
    }
    # Mirrors the real dict shape `_submit_native_exit` stamps at submit time:
    # "exit_client_order_id" identifies THIS leg's own order so the retry can
    # look up its exact quantity/filled_qty (REDESIGN — replaces the deleted
    # "exit_fill_baseline" time-window heuristic).
    strategy._pending_native_exit = {
        "reason": "take_profit_1",
        "intended_price": 100.0,
        "exit_price": 110.0,
        "intended_time": 1_000.0,
        "close_pct": 50.0,
        "direction": "LONG",
        "quantity": 1.0,
        "exit_client_order_id": "EXIT-CID",
    }
    fake_cache = _FakeCache({"EXIT-CID": _FakeOrder("EXIT-CID", quantity=1.0, filled_qty=0.4)})
    monkeypatch.setattr(YAMLSignalStrategy, "cache", property(lambda self: fake_cache), raising=False)
    factory = _FakeOrderFactory()
    monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)
    submitted: list[dict] = []
    monkeypatch.setattr(YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True)
    strategy.close_all_positions = lambda iid: pytest.fail("partial retry must not flatten")

    strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

    assert len(submitted) == 1
    assert submitted[0]["reduce_only"] is True
    # THE regression assertion: 1.0 (order.quantity) - 0.4 (order.filled_qty)
    # = 0.6, NOT the untouched 1.0 the bug used to resubmit.
    assert str(submitted[0]["quantity"]) == "0.600"
    assert strategy._pending_native_exit is not None, "gate must never be cleared by a rejection handler"


def test_leg_fully_filled_then_reject_does_not_resubmit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If THIS leg's fills already satisfy the full intent, retry must no-op
    (fail-closed: critical log + gate preserved), never resubmit a positive
    quantity that would over-close the position."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position("LONG")
    strategy._native_open_trade = {
        "entry_quantity": 2.0,
        "exit_fill_quantity": 1.0,
        "remaining_quantity": 1.0,
    }
    flag = {
        "reason": "take_profit_1",
        "intended_price": 100.0,
        "exit_price": 110.0,
        "intended_time": 1_000.0,
        "close_pct": 50.0,
        "direction": "LONG",
        "quantity": 1.0,
        "exit_client_order_id": "EXIT-CID",
    }
    strategy._pending_native_exit = flag
    fake_cache = _FakeCache({"EXIT-CID": _FakeOrder("EXIT-CID", quantity=1.0, filled_qty=1.0)})
    monkeypatch.setattr(YAMLSignalStrategy, "cache", property(lambda self: fake_cache), raising=False)
    factory = _FakeOrderFactory()
    monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)
    submitted: list[dict] = []
    monkeypatch.setattr(YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True)
    strategy.close_all_positions = lambda iid: pytest.fail("partial retry must not flatten")

    strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

    assert submitted == [], "leg already fully filled — nothing left to resubmit"
    assert strategy._pending_native_exit is flag, "gate must never be cleared by a rejection handler"


def test_no_fill_of_leg_yet_resubmits_full_original_intent_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Determinism guard: the untouched normal case (no fill of THIS leg
    before the retry) must resubmit the bit-identical original intent —
    matches today's behavior exactly."""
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
        "exit_client_order_id": "EXIT-CID",
    }
    fake_cache = _FakeCache({"EXIT-CID": _FakeOrder("EXIT-CID", quantity=1.0, filled_qty=0.0)})
    monkeypatch.setattr(YAMLSignalStrategy, "cache", property(lambda self: fake_cache), raising=False)
    factory = _FakeOrderFactory()
    monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)
    submitted: list[dict] = []
    monkeypatch.setattr(YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True)
    strategy.close_all_positions = lambda iid: pytest.fail("partial retry must not flatten")

    strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

    assert len(submitted) == 1
    assert str(submitted[0]["quantity"]) == "1.000"
