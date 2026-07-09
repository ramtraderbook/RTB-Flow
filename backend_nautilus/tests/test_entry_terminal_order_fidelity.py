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
