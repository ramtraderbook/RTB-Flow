"""Tests for the residual ENTRY-path structural gap (backtest <-> paper/real):

``_submit_native_entry`` used to trust that ``submit_order()`` succeeded and
only handled rejection via the ASYNC callback, missing SYNCHRONOUS
terminal-without-fill outcomes (Group 1a) and CANCEL/EXPIRE terminal states
(Group 1b), both of which can leave the D1 daily/cooldown counters consumed
for a position the venue never actually opened.

Unlike the existing D1/A2 tests in test_entry_fidelity_fixes.py (which stub
``_submit_native_entry`` wholesale), these tests drive the REAL method through
a fake ``order_factory``/``submit_order`` pair that synchronously mutates
``order.status`` and dispatches the matching Nautilus event callback — the
same interaction pattern Nautilus itself uses for a sync deny/reject.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from nautilus_trader.model.enums import OrderStatus
from nautilus_trader.model.identifiers import ClientOrderId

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


def _prime_evaluate_strategy_real_submit(strat: YAMLSignalStrategy) -> None:
    """Same setup as test_entry_fidelity_fixes._prime_evaluate_strategy, but
    WITHOUT stubbing ``_submit_native_entry`` — the real method runs."""
    strat._sim = None  # native lane
    strat._strategies = {  # type: ignore[assignment]
        "s": SimpleNamespace(
            enabled=True,
            cooldown_seconds=0,
            max_daily_trades=100,
            stop_loss=SimpleNamespace(type="fixed_pct"),
            allowed_market_modes=None,
            name="s",
        )
    }
    strat._trigger_evaluator = SimpleNamespace(  # type: ignore[assignment]
        evaluate_strategy=lambda strategy, ctx, now_ms: SimpleNamespace(
            signal="LONG", stop_loss_price=95_000.0
        )
    )
    strat._context = SimpleNamespace(is_valid=lambda t: True, is_stale=lambda t: False)
    strat._get_current_price = lambda: 100_000.0  # type: ignore[assignment]
    strat._create_signal = lambda strategy, evaluation, price, now_ms: Signal(  # type: ignore[assignment]
        type=SignalType.LONG, strategy_name="s", timestamp=now_ms, price=price, position_size_pct=10.0
    )
    strat._load_exit_config = lambda strategy: None  # type: ignore[assignment]


def _install_sync_terminal_submit(strat: YAMLSignalStrategy, *, terminal_status, reason: str):
    """Install a fake order_factory + submit_order that SYNCHRONOUSLY mutates
    order.status to ``terminal_status`` and, for DENIED/REJECTED, dispatches
    the matching on_order_denied/on_order_rejected callback BEFORE
    submit_order() returns — mirroring Nautilus's real sync-dispatch behaviour
    (e.g. qty > instrument.max_quantity denies inline).

    Returns the Mock/callable used as submit_order (for `.called` assertions).
    """
    order = SimpleNamespace(client_order_id="CID-ENTRY-SYNC", status=OrderStatus.INITIALIZED)
    factory = Mock()
    factory.market.return_value = order

    def _fake_submit(submitted_order):
        submitted_order.status = terminal_status
        if terminal_status == OrderStatus.DENIED:
            strat.on_order_denied(
                SimpleNamespace(reason=reason, client_order_id=submitted_order.client_order_id)
            )
        elif terminal_status == OrderStatus.REJECTED:
            strat.on_order_rejected(
                SimpleNamespace(reason=reason, client_order_id=submitted_order.client_order_id)
            )

    submit_mock = Mock(side_effect=_fake_submit)
    strat.submit_order = submit_mock
    return factory, submit_mock, order


# ── Group 1a — synchronous denial/rejection leak ─────────────────────────────

def test_sync_denied_entry_returns_false_direct_call() -> None:
    """Direct-call contract: order.status==DENIED after submit_order() ⇒
    _submit_native_entry must return False (not the stale `return True`)."""
    strat = _build_strategy()
    strat._instrument_id = None  # no kernel cache → legacy quantize fallback
    strat._current_position = object()
    strat._open_native_position_id = strat._TENTATIVE_POSITION_ID
    factory, submit_mock, order = _install_sync_terminal_submit(
        strat, terminal_status=OrderStatus.DENIED, reason="MAX_QUANTITY"
    )

    sig = Signal(type=SignalType.LONG, strategy_name="s", timestamp=0, price=100_000.0, position_size_pct=10.0)
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = factory
        result = strat._submit_native_entry(sig, price=100_000.0, now_ms=1_000)

    assert submit_mock.called
    assert order.status == OrderStatus.DENIED
    assert result is False
    # Rollback must have fully released the tentative locks.
    assert strat._current_position is None
    assert strat._pending_native_entry is None
    assert strat._open_native_position_id is None


def test_sync_rejected_entry_returns_false_direct_call() -> None:
    strat = _build_strategy()
    strat._instrument_id = None
    factory, submit_mock, order = _install_sync_terminal_submit(
        strat, terminal_status=OrderStatus.REJECTED, reason="INSUFFICIENT_MARGIN"
    )

    sig = Signal(type=SignalType.LONG, strategy_name="s", timestamp=0, price=100_000.0, position_size_pct=10.0)
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = factory
        result = strat._submit_native_entry(sig, price=100_000.0, now_ms=1_000)

    assert result is False
    assert strat._pending_native_entry is None


def test_sync_canceled_entry_returns_false_direct_call() -> None:
    """FIX B: order.status==CANCELED after submit_order() (a synchronously
    terminated entry that never opened a position) must ALSO return False —
    same leak class as DENIED/REJECTED, just via a different terminal status.
    No on_order_canceled dispatch here (mirrors the sync-deny fixture's own
    scope): the defensive `_rollback_tentative_native_entry()` call inside
    `_submit_native_entry` itself must be what releases the locks."""
    strat = _build_strategy()
    strat._instrument_id = None
    strat._current_position = object()
    strat._open_native_position_id = strat._TENTATIVE_POSITION_ID
    factory, submit_mock, order = _install_sync_terminal_submit(
        strat, terminal_status=OrderStatus.CANCELED, reason="n/a"
    )

    sig = Signal(type=SignalType.LONG, strategy_name="s", timestamp=0, price=100_000.0, position_size_pct=10.0)
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = factory
        result = strat._submit_native_entry(sig, price=100_000.0, now_ms=1_000)

    assert submit_mock.called
    assert order.status == OrderStatus.CANCELED
    assert result is False
    assert strat._current_position is None
    assert strat._pending_native_entry is None
    assert strat._open_native_position_id is None


def test_sync_expired_entry_returns_false_direct_call() -> None:
    """FIX B: order.status==EXPIRED after submit_order() must also return
    False (same rationale as the CANCELED case above)."""
    strat = _build_strategy()
    strat._instrument_id = None
    strat._current_position = object()
    strat._open_native_position_id = strat._TENTATIVE_POSITION_ID
    factory, submit_mock, order = _install_sync_terminal_submit(
        strat, terminal_status=OrderStatus.EXPIRED, reason="n/a"
    )

    sig = Signal(type=SignalType.LONG, strategy_name="s", timestamp=0, price=100_000.0, position_size_pct=10.0)
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = factory
        result = strat._submit_native_entry(sig, price=100_000.0, now_ms=1_000)

    assert submit_mock.called
    assert order.status == OrderStatus.EXPIRED
    assert result is False
    assert strat._current_position is None
    assert strat._pending_native_entry is None
    assert strat._open_native_position_id is None


def test_sync_filled_entry_still_returns_true_direct_call() -> None:
    """Regression guard for the CRITICAL warning in the delegate prompt: a SYNC
    FILL also nulls `_pending_native_entry` (via on_order_filled), so gating on
    that attribute (instead of order.status) would false-negative a real fill.
    Simulate a sync FILL by only mutating order.status to FILLED (no event
    dispatch needed for this contract — we assert on the RETURN VALUE, which
    must stay True for any non-denied/rejected terminal status)."""
    strat = _build_strategy()
    strat._instrument_id = None
    factory, submit_mock, order = _install_sync_terminal_submit(
        strat, terminal_status=OrderStatus.FILLED, reason="n/a"
    )

    sig = Signal(type=SignalType.LONG, strategy_name="s", timestamp=0, price=100_000.0, position_size_pct=10.0)
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = factory
        result = strat._submit_native_entry(sig, price=100_000.0, now_ms=1_000)

    assert order.status == OrderStatus.FILLED
    assert result is True


def test_sync_denial_end_to_end_through_evaluate_no_consumption() -> None:
    """End-to-end through _evaluate with the REAL _submit_native_entry (not
    stubbed): a sync-denied entry must consume NO daily slot/cooldown and
    leave NO orphan signal — matching the D1 contract for a refused entry."""
    strat = _build_strategy()
    strat._instrument_id = None
    _prime_evaluate_strategy_real_submit(strat)
    _factory, _submit_mock, _order = _install_sync_terminal_submit(
        strat, terminal_status=OrderStatus.DENIED, reason="MAX_QUANTITY"
    )

    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.OpenPosition.from_signal",
        return_value=object(),
    ), patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _factory
        strat._evaluate(300_000.0)

    assert strat._daily_count.get("s", 0) == 0
    assert "s" not in strat._last_signal_time
    assert len(strat.signals) == 0
    assert strat._pending_native_entry is None


# ── Group 1b — cancel/expire terminal states ─────────────────────────────────

def _accept_native_entry_stubbed(strat: YAMLSignalStrategy) -> None:
    """Drive _evaluate with _submit_native_entry STUBBED to accept, so the D1
    counters are consumed and the refund snapshot is armed (mirrors
    test_entry_fidelity_fixes._accept_native_entry)."""
    _prime_evaluate_strategy_real_submit(strat)
    strat._submit_native_entry = lambda sig, price, now_ms: True  # type: ignore[assignment]
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.OpenPosition.from_signal",
        return_value=object(),
    ):
        strat._evaluate(300_000.0)


def test_canceled_entry_order_rolls_back_and_refunds() -> None:
    strat = _build_strategy()
    _accept_native_entry_stubbed(strat)
    assert strat._daily_count.get("s", 0) == 1
    assert strat._pending_entry_refund is not None

    # Native entry still in flight → a CANCEL arrives (e.g. venue outage).
    strat._pending_native_entry = {"strategy_name": "s"}
    strat._pending_native_exit = None
    strat._current_position = object()
    strat.on_order_canceled(SimpleNamespace(reason="EXCHANGE_OUTAGE", client_order_id=None))

    assert strat._daily_count.get("s", 0) == 0
    assert "s" not in strat._last_signal_time
    assert len(strat.signals) == 0
    assert strat._pending_entry_refund is None
    assert strat._pending_native_entry is None
    assert strat._current_position is None


def test_expired_entry_order_rolls_back_and_refunds() -> None:
    strat = _build_strategy()
    _accept_native_entry_stubbed(strat)
    assert strat._daily_count.get("s", 0) == 1

    strat._pending_native_entry = {"strategy_name": "s"}
    strat._pending_native_exit = None
    strat._current_position = object()
    # Expiry events may carry no reason at all.
    strat.on_order_expired(SimpleNamespace(client_order_id=None))

    assert strat._daily_count.get("s", 0) == 0
    assert len(strat.signals) == 0
    assert strat._pending_native_entry is None
    assert strat._current_position is None


def test_canceled_bracket_leg_does_not_refund_or_rollback() -> None:
    """A routine bracket SL/TP leg cancel (on position close) must NOT be
    mistaken for an entry-order cancel: no pending entry ⇒ no refund, no
    rollback of an (unrelated, already-open) `_current_position`."""
    strat = _build_strategy()
    _accept_native_entry_stubbed(strat)
    daily_before = strat._daily_count.get("s", 0)
    assert daily_before == 1

    # Entry already FILLED (consumption final): no pending entry/exit, and a
    # live position + bracket SL id are in place, as they would be post-fill.
    strat._pending_native_entry = None
    strat._pending_native_exit = None
    sentinel_position = object()
    strat._current_position = sentinel_position
    strat._bracket_sl_id = "SL-CID-1"

    strat.on_order_canceled(SimpleNamespace(reason="OCO_CANCEL", client_order_id="SL-CID-1"))

    # No refund (counters untouched) and no rollback (position lock intact).
    assert strat._daily_count.get("s", 0) == daily_before
    assert strat._current_position is sentinel_position


# ── Judgment-day r2 regression — routine bracket-leg cancel race ─────────────
#
# `_cancel_bracket_orders` is called by `_submit_native_exit` right before a
# condition exit (max_hold/context_invalidation/EOD) sets `_pending_native_exit`
# and calls `close_all_positions`. Nautilus delivers the resulting
# OrderCanceled/OrderExpired events for those legs ASYNCHRONOUSLY, so they can
# arrive AFTER `_pending_native_exit` is already set. Before the fix, the new
# on_order_canceled/on_order_expired handlers misrouted these routine cancels
# into `_handle_exit_rejection`'s retry/refund machinery — burning exit-retry
# budget and re-asserting a redundant close_all_positions.


def test_routine_bracket_cancel_with_pending_exit_does_not_burn_retry_budget() -> None:
    """A bracket-leg cancel WE submitted ourselves (tracked in
    `_native_routine_cancel_ids`) must be ignored even when
    `_pending_native_exit` is already set for the condition exit that
    triggered the cancel — it must NOT increment `_native_exit_rejection_count`
    nor re-assert `close_all_positions`."""
    strat = _build_strategy()
    strat._instrument_id = object()
    strat._current_position = object()
    strat._pending_native_exit = {
        "reason": "max_hold",
        "intended_price": 100_000.0,
        "exit_price": None,
        "intended_time": 1_000,
        "close_pct": 100.0,
    }
    strat._native_exit_rejection_count = 0
    strat._native_routine_cancel_ids = {"SL-CID-ROUTINE"}
    strat.close_all_positions = Mock()  # type: ignore[method-assign]

    strat.on_order_canceled(
        SimpleNamespace(reason="STRATEGY_CANCEL", client_order_id="SL-CID-ROUTINE")
    )

    assert strat._native_exit_rejection_count == 0
    assert not strat.close_all_positions.called
    # The tracked cid is consumed (discard-and-return), not left dangling.
    assert "SL-CID-ROUTINE" not in strat._native_routine_cancel_ids
    # The pending exit intent is untouched (still in-flight).
    assert strat._pending_native_exit is not None


def test_genuine_entry_cancel_still_refunds_and_rolls_back_when_routine_ids_present() -> None:
    """A cid NOT tracked in `_native_routine_cancel_ids` (a genuine in-flight
    ENTRY cancel) must still route through the refund/rollback branch even
    while an unrelated routine cancel id is tracked (proves the guard is
    scoped by cid, not a blanket suppression)."""
    strat = _build_strategy()
    _accept_native_entry_stubbed(strat)
    assert strat._daily_count.get("s", 0) == 1
    assert strat._pending_entry_refund is not None

    strat._pending_native_entry = {"strategy_name": "s"}
    strat._pending_native_exit = None
    strat._current_position = object()
    # An unrelated bracket-leg cancel is in-flight from a DIFFERENT position —
    # its cid must not swallow this entry cancel.
    strat._native_routine_cancel_ids = {"SL-CID-UNRELATED"}

    strat.on_order_canceled(
        SimpleNamespace(reason="EXCHANGE_OUTAGE", client_order_id="CID-ENTRY-INFLIGHT")
    )

    assert strat._daily_count.get("s", 0) == 0
    assert "s" not in strat._last_signal_time
    assert len(strat.signals) == 0
    assert strat._pending_entry_refund is None
    assert strat._pending_native_entry is None
    assert strat._current_position is None
    # The unrelated routine id is untouched.
    assert "SL-CID-UNRELATED" in strat._native_routine_cancel_ids


def test_cancel_bracket_orders_tracks_cancelled_leg_ids() -> None:
    """`_cancel_bracket_orders` must record every leg cid it cancels into
    `_native_routine_cancel_ids` BEFORE calling cancel_order, so the async
    OrderCanceled/OrderExpired event for that leg is recognized as routine."""
    strat = _build_strategy()
    strat._bracket_sl_id = "SL-CID-1"
    strat._bracket_tp1_id = "TP1-CID-1"
    strat._bracket_tp2_id = None

    open_order = SimpleNamespace(is_closed=False)
    strat.cancel_order = Mock()  # type: ignore[method-assign]

    def _strict_order(cid):
        # Enforces the REAL Cache.order() contract (Cython-typed
        # `cpdef Order order(self, ClientOrderId client_order_id)`,
        # cache.pyx:4632) — a bare str MUST raise TypeError there, so this
        # fake must never be more permissive than the real dependency.
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Cache.order() requires a ClientOrderId, got {type(cid).__name__} ({cid!r})"
            )
        open_order.client_order_id = cid.value
        return open_order

    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = SimpleNamespace(order=_strict_order)
        strat._cancel_bracket_orders()

    strat.cancel_order.assert_called()
    assert strat._native_routine_cancel_ids == {"SL-CID-1", "TP1-CID-1"}
    assert strat._bracket_sl_id is None
    assert strat._bracket_tp1_id is None
