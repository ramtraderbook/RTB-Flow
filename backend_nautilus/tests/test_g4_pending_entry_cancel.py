"""Unit tests — G4 (JD RONDA 2 re-audit) strategy-side helper
`YAMLSignalStrategy.cancel_pending_native_entry`.

Context: a stuck in-flight ENTRY order (submitted just before/during a WS gap,
not yet confirmed filled by `on_order_filled`) can fill BLIND during the gap
into an unmanaged position, since `on_bar` also stops running on the same WS
outage. The live-only stale-position watchdog
(`scripts/run_live_nautilus.py::_StalePositionWatchdogThread`) schedules a call
to this helper when it detects `_pending_native_entry is not None` and
critical aggTrade staleness (see `test_stale_position_watchdog.py`'s
`TestG4StalePendingEntryCancel` for the watchdog-side tests). This file tests
the strategy-side cancel helper itself: gating (live-only, idempotent,
no-op-when-nothing-pending, no-op-when-order-already-closed) and that a
successful `cancel_order` call routes through the EXISTING
`_handle_exit_rejection` machinery on the resulting terminal event (no new
rollback logic was added — `cancel_pending_native_entry` only submits the
cancel).

MUST run under .venv-nautilus:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_g4_pending_entry_cancel.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this file
(under backend_nautilus/tests/) is NOT collected by a bare `pytest` run.
"""
from __future__ import annotations

import pytest

from nautilus_trader.model.identifiers import ClientOrderId, InstrumentId

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


class _FakeOrder:
    def __init__(self, client_order_id: str, is_closed: bool = False) -> None:
        self.client_order_id = client_order_id
        self.is_closed = is_closed


class _FakeCache:
    """Enforces the REAL ``Cache.order()`` contract (Cython-typed
    ``cpdef Order order(self, ClientOrderId client_order_id)``,
    ``cache.pyx:4632`` — a bare ``str`` raises ``TypeError`` there). MUST
    NEVER be more permissive than the real dependency (mem #2679: a
    str-coercing fake hid a production dead-code bug for two full JD
    rounds; the exact same class of bug independently existed in
    ``cancel_pending_native_entry`` — this fake used to hide it too)."""

    def __init__(self, orders: dict) -> None:
        self._orders = orders

    def order(self, cid):
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Cache.order() requires a ClientOrderId, got {type(cid).__name__} ({cid!r})"
            )
        return self._orders.get(str(cid))


def _build_strategy(live_mode: bool = True) -> YAMLSignalStrategy:
    """Kernel-free strategy builder (mirrors test_native_exit_rejection._build_strategy)."""
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    strategy = YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
            live_mode=live_mode,
        )
    )
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    return strategy


def _patch_cache(monkeypatch: pytest.MonkeyPatch, orders: dict) -> None:
    """`cache` is a Cython getset_descriptor on the Nautilus base Actor/Strategy
    class — it cannot be assigned on an instance (raises AttributeError), only
    monkeypatched at the class level (same pattern the exit-rejection test
    suite already uses for `order_factory`)."""
    monkeypatch.setattr(
        YAMLSignalStrategy, "cache",
        property(lambda self: _FakeCache(orders)), raising=False,
    )


class TestCancelPendingNativeEntry:
    def test_cancels_working_order_when_pending_and_live(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        strategy = _build_strategy(live_mode=True)
        strategy._pending_native_entry = {
            "strategy_name": "momentum_long",
            "client_order_id": "O-1",
        }
        order = _FakeOrder("O-1", is_closed=False)
        _patch_cache(monkeypatch, {"O-1": order})
        cancel_calls: list = []
        strategy.cancel_order = lambda o: cancel_calls.append(o)  # type: ignore[assignment]

        result = strategy.cancel_pending_native_entry()

        assert result is True
        assert cancel_calls == [order]
        assert strategy._pending_entry_cancel_in_flight is True
        # No rollback here — this method only SUBMITS the cancel; the actual
        # rollback/refund happens asynchronously via on_order_canceled ->
        # _handle_exit_rejection when the terminal event arrives.
        assert strategy._pending_native_entry is not None

    def test_no_op_when_nothing_pending(self) -> None:
        strategy = _build_strategy(live_mode=True)
        strategy._pending_native_entry = None
        cancel_calls: list = []
        strategy.cancel_order = lambda o: cancel_calls.append(o)  # type: ignore[assignment]

        result = strategy.cancel_pending_native_entry()

        assert result is False
        assert cancel_calls == []

    def test_no_op_in_backtest_live_mode_false(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        strategy = _build_strategy(live_mode=False)
        strategy._pending_native_entry = {
            "strategy_name": "momentum_long",
            "client_order_id": "O-1",
        }
        order = _FakeOrder("O-1", is_closed=False)
        _patch_cache(monkeypatch, {"O-1": order})
        cancel_calls: list = []
        strategy.cancel_order = lambda o: cancel_calls.append(o)  # type: ignore[assignment]

        result = strategy.cancel_pending_native_entry()

        assert result is False
        assert cancel_calls == []

    def test_no_op_when_order_already_closed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A pending entry whose order has ALREADY resolved (filled/rejected)
        but whose dict has not yet been cleared by the async event handler —
        do not double-cancel a closed order."""
        strategy = _build_strategy(live_mode=True)
        strategy._pending_native_entry = {
            "strategy_name": "momentum_long",
            "client_order_id": "O-1",
        }
        order = _FakeOrder("O-1", is_closed=True)
        _patch_cache(monkeypatch, {"O-1": order})
        cancel_calls: list = []
        strategy.cancel_order = lambda o: cancel_calls.append(o)  # type: ignore[assignment]

        result = strategy.cancel_pending_native_entry()

        assert result is False
        assert cancel_calls == []

    def test_no_op_when_client_order_id_missing(self) -> None:
        """Defensive: a pending-entry dict without a recorded cid (e.g. a
        lightweight test double built before this helper existed) cannot be
        looked up — no-op rather than raising."""
        strategy = _build_strategy(live_mode=True)
        strategy._pending_native_entry = {"strategy_name": "momentum_long"}
        cancel_calls: list = []
        strategy.cancel_order = lambda o: cancel_calls.append(o)  # type: ignore[assignment]

        result = strategy.cancel_pending_native_entry()

        assert result is False
        assert cancel_calls == []

    def test_idempotent_does_not_resubmit_while_already_in_flight(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        strategy = _build_strategy(live_mode=True)
        strategy._pending_native_entry = {
            "strategy_name": "momentum_long",
            "client_order_id": "O-1",
        }
        order = _FakeOrder("O-1", is_closed=False)
        _patch_cache(monkeypatch, {"O-1": order})
        cancel_calls: list = []
        strategy.cancel_order = lambda o: cancel_calls.append(o)  # type: ignore[assignment]

        first = strategy.cancel_pending_native_entry()
        second = strategy.cancel_pending_native_entry()

        assert first is True
        assert second is False
        assert len(cancel_calls) == 1

    def test_cancel_order_exception_clears_in_flight_guard_for_retry(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        strategy = _build_strategy(live_mode=True)
        strategy._pending_native_entry = {
            "strategy_name": "momentum_long",
            "client_order_id": "O-1",
        }
        order = _FakeOrder("O-1", is_closed=False)
        _patch_cache(monkeypatch, {"O-1": order})

        def _boom(o):
            raise RuntimeError("venue unreachable")

        strategy.cancel_order = _boom  # type: ignore[assignment]

        result = strategy.cancel_pending_native_entry()

        assert result is False
        assert strategy._pending_entry_cancel_in_flight is False, "must remain retryable"

    def test_cancel_confirmation_routes_through_existing_rollback_path(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The resulting async cancel event is NOT special-cased by this
        helper — it must route through the EXISTING on_order_canceled ->
        _handle_exit_rejection machinery, which already handles "an ENTRY
        order was rejected/denied/canceled/expired" by rolling back the
        tentative state and refunding D1 counters. No new logic was added on
        the confirmation side (only the cid bookkeeping + the submit)."""
        strategy = _build_strategy(live_mode=True)
        strategy._current_position = object()
        strategy._pending_native_entry = {
            "strategy_name": "momentum_long",
            "intended_price": 100.0,
            "intended_time": 1_000.0,
            "client_order_id": "O-1",
        }
        order = _FakeOrder("O-1", is_closed=False)
        _patch_cache(monkeypatch, {"O-1": order})
        strategy.cancel_order = lambda o: None  # type: ignore[assignment]

        submitted = strategy.cancel_pending_native_entry()
        assert submitted is True

        class _FakeCanceledEvent:
            reason = "USER_CANCEL"
            client_order_id = "O-1"

        strategy.on_order_canceled(_FakeCanceledEvent())

        assert strategy._current_position is None
        assert strategy._pending_native_entry is None
        assert strategy._pending_entry_cancel_in_flight is False


class TestSubmitNativeEntryRecordsClientOrderId:
    """G4: the entry-submission path must stash THIS order's own
    client_order_id onto `_pending_native_entry` so the watchdog's cancel
    helper can look it up later — the pre-existing
    `_native_submitted_client_ids` set is write-only bookkeeping and cannot be
    used to isolate a SPECIFIC pending entry's id."""

    def test_submitted_entry_order_cid_is_recorded_on_pending_entry(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend_nautilus.signals.models import Signal, SignalType

        strategy = _build_strategy(live_mode=True)

        class _FakeSubmittedOrder:
            client_order_id = "O-ENTRY-1"
            status = None

        class _FakeOrderFactory:
            def market(self, **kwargs):
                return _FakeSubmittedOrder()

        monkeypatch.setattr(
            YAMLSignalStrategy, "order_factory",
            property(lambda self: _FakeOrderFactory()), raising=False,
        )
        submitted: list = []
        monkeypatch.setattr(
            YAMLSignalStrategy, "submit_order",
            lambda self, order: submitted.append(order), raising=True,
        )

        sig = Signal(
            type=SignalType.LONG,
            strategy_name="test_strategy",
            timestamp=1_000.0,
            price=50_000.0,
            convergence_score=80,
            market_mode="trend",
            evaluation=None,
        )
        # Give the strategy enough equity to size a valid quantity.
        strategy._native_current_equity = 10_000.0

        result = strategy._submit_native_entry(sig, price=50_000.0, now_ms=1_000.0)

        assert result is True
        assert submitted, "order must have been submitted"
        assert strategy._pending_native_entry is not None
        assert strategy._pending_native_entry.get("client_order_id") == "O-ENTRY-1"
