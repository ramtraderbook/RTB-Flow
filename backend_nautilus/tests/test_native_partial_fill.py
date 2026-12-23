"""Unit tests for Nautilus-native partial fill ledger behavior."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig
from backend_nautilus.tests._native_stub import open_order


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


def _fill_event(
    *,
    quantity: float,
    commission: float,
    position_id: str = "POS-1",
    order_side: str = "BUY",
    client_order_id: str = "CID-ENTRY",
) -> SimpleNamespace:
    return SimpleNamespace(
        ts_event=1_773_148_200_000_000_000,
        client_order_id=client_order_id,
        order_id="OID-1",
        position_id=position_id,
        order_side=order_side,
        last_px=83_500.0,
        last_qty=quantity,
        commission=commission,
    )


def test_strategy_owns_native_event_ledger_and_preserves_trade_history_alias() -> None:
    strategy = _build_strategy()

    assert strategy.native_trade_history is strategy._native_ledger.native_trade_history
    assert strategy.native_order_events is strategy._native_ledger.order_events
    assert strategy.native_position_events is strategy._native_ledger.position_events


def test_followup2_entry_fill_records_capital_at_entry() -> None:
    """Follow-up #2 (R3-001): drive the REAL entry-fill path and assert
    capital_at_entry lands on the native trade dict as the rolling equity at entry."""
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")
    strategy.on_order_filled(_fill_event(quantity=0.10, commission=0.02))

    trade = strategy.native_trade_history[0]
    # First trade opens at the initial capital (1000.0 from _build_strategy).
    assert trade["capital_at_entry"] == 1_000.0
    # And it survives into the metrics export.
    exported = strategy.native_trades_for_metrics()[0]
    assert exported["capital_at_entry"] == 1_000.0


def test_followup2_partial_close_carries_capital_at_entry_to_remainder() -> None:
    """R3-002: the remainder leg carries the SAME entry equity (not re-snapshotted)."""
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT"})
    strategy.on_order_filled(_fill_event(quantity=0.20, commission=0.04))
    strategy._pending_native_exit_reason = "take_profit_1"
    strategy._pending_native_exit = {
        "intended_price": 83_700.0, "exit_price": 83_700.0,
        "intended_time": 1_773_148_250_000_000_000, "close_pct": 50.0,
    }
    strategy.on_order_filled(
        _fill_event(quantity=0.10, commission=0.02, order_side="SELL",
                    client_order_id="CID-EXIT")
    )
    strategy.on_position_changed(
        SimpleNamespace(ts_event=1_773_148_300_000_000_000, position_id="POS-1",
                        signed_qty=0.10, avg_px_close=83_750.0, realized_pnl=6.25)
    )
    partial_trade = strategy.native_trade_history[0]
    remaining_trade = strategy.native_trade_history[1]
    # Both legs of one position normalize by the SAME entry equity (1000.0).
    assert partial_trade["capital_at_entry"] == 1_000.0
    assert remaining_trade["capital_at_entry"] == 1_000.0


def test_entry_partial_fills_aggregate_into_one_native_trade_row() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")

    strategy.on_order_filled(_fill_event(quantity=0.10, commission=0.02))
    strategy.on_order_filled(_fill_event(quantity=0.15, commission=0.03))

    assert len(strategy.native_trade_history) == 1
    trade = strategy.native_trade_history[0]
    assert trade["entry_quantity"] == 0.25
    assert trade["entry_fee"] == 0.05
    assert trade["status"] == "OPEN"
    assert strategy._native_ledger.sanity_counters["commission_events"] == 2


def test_position_closed_records_realized_pnl_and_equity_snapshot() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")
    strategy.on_order_filled(_fill_event(quantity=0.10, commission=0.02))

    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=1_773_148_500_000_000_000,
            position_id="POS-1",
            avg_px_close=83_750.0,
            realized_pnl=12.5,
        )
    )

    trade = strategy.native_trade_history[0]
    assert trade["status"] == "CLOSED"
    assert trade["realized_pnl"] == 12.5
    assert strategy._native_ledger.equity_snapshots == [
        {
            "timestamp": 1_773_148_500_000_000_000,
            "equity": 1_012.5,
            "peak": 1_012.5,
            "drawdown_pct": 0.0,
        }
    ]


def test_position_changed_updates_remaining_quantity_on_open_trade() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")
    strategy.on_order_filled(_fill_event(quantity=0.25, commission=0.05))

    strategy.on_position_changed(
        SimpleNamespace(
            ts_event=1_773_148_300_000_000_000,
            position_id="POS-1",
            signed_qty=0.12,
        )
    )

    assert strategy.native_trade_history[0]["position_id"] == "POS-1"
    assert strategy.native_trade_history[0]["remaining_quantity"] == 0.12
    assert strategy.native_position_events[0]["event_type"] == "position_changed"


def test_exit_partial_fills_aggregate_fee_and_quantity_before_position_close() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT-1", "CID-EXIT-2"})
    strategy.on_order_filled(_fill_event(quantity=0.25, commission=0.05))
    strategy._pending_native_exit = {"intended_price": 83_700.0, "exit_price": 83_700.0}

    strategy.on_order_filled(
        _fill_event(
            quantity=0.10,
            commission=0.02,
            order_side="SELL",
            client_order_id="CID-EXIT-1",
        )
    )
    strategy.on_order_filled(
        _fill_event(
            quantity=0.15,
            commission=0.03,
            order_side="SELL",
            client_order_id="CID-EXIT-2",
        )
    )
    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=1_773_148_500_000_000_000,
            position_id="POS-1",
            avg_px_close=83_750.0,
            realized_pnl=12.5,
        )
    )

    trade = strategy.native_trade_history[0]
    assert trade["exit_fill_quantity"] == 0.25
    assert trade["exit_fee"] == 0.05
    assert trade["exit_fill_price"] == 83_500.0
    assert trade["exit_price"] == 83_750.0


def test_position_changed_partial_close_creates_closed_trade_and_preserves_remaining_open_trade() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT"})
    strategy.on_order_filled(_fill_event(quantity=0.20, commission=0.04))
    strategy._pending_native_exit_reason = "take_profit_1"
    strategy._pending_native_exit = {
        "intended_price": 83_700.0,
        "exit_price": 83_700.0,
        "intended_time": 1_773_148_250_000_000_000,
        "close_pct": 50.0,
    }
    strategy.on_order_filled(
        _fill_event(
            quantity=0.10,
            commission=0.02,
            order_side="SELL",
            client_order_id="CID-EXIT",
        )
    )

    strategy.on_position_changed(
        SimpleNamespace(
            ts_event=1_773_148_300_000_000_000,
            position_id="POS-1",
            signed_qty=0.10,
            avg_px_close=83_750.0,
            realized_pnl=6.25,
        )
    )

    assert len(strategy.native_trade_history) == 2
    partial_trade = strategy.native_trade_history[0]
    remaining_trade = strategy.native_trade_history[1]

    assert partial_trade["status"] == "CLOSED"
    assert partial_trade["is_partial"] is True
    assert partial_trade["exit_reason"] == "take_profit_1"
    assert partial_trade["entry_quantity"] == 0.10
    # R5-4: the FIRST-closed leg carries the FULL entry fee (0.04), matching
    # NT realizing the entire entry commission at the first close, so pnl_gross
    # reconstructs per leg. Money (realized_pnl/equity) is unchanged; only the
    # per-leg entry_fee attribution moved (Σ across legs still 0.04).
    assert partial_trade["entry_fee"] == 0.04
    assert partial_trade["exit_fee"] == 0.02
    assert partial_trade["realized_pnl"] == 6.25

    assert remaining_trade["status"] == "OPEN"
    assert remaining_trade["entry_quantity"] == 0.10
    assert remaining_trade["entry_fee"] == 0.0  # F-4: remainder carries no entry fee
    assert remaining_trade["remaining_quantity"] == 0.10
    assert remaining_trade.get("exit_fee") is None
    assert remaining_trade.get("exit_fill_quantity") is None
    assert strategy._native_current_equity == 1_006.25
    assert strategy._native_ledger.equity_snapshots[-1]["equity"] == 1_006.25


def test_tp1_partial_close_resizes_bracket_sl_down_to_remaining_qty() -> None:
    """Regression for nautilus/native-bracket-exits/sl-overfill-flip-fix (mem #2558).

    The native SL is submitted at the FULL entry qty. `reduce_only` does NOT
    reliably auto-cap it: across a MULTI-SLICE fill (the production path — each
    synthetic quote is sized to its own tiny aggTrade) the SimulatedExchange clamp
    reads a STALE position after the first slice and OVERFILLS, flipping the
    remainder into a naked reverse SHORT (measured in a real engine: entry LONG
    0.010, TP1 0.005, SL submitted 0.010 fills 0.003+0.007=0.010 → naked SHORT
    0.005). The fix sizes the SL to the confirmed remainder: on a TP1 partial
    close, `_record_native_partial_close` calls `_resize_bracket_sl_to_remaining`,
    which modify_orders the resting SL qty DOWN to the exchange-confirmed remaining.

    Drives the REAL production bracket path (`_native_bracket_exits=True` +
    `_bracket_tp1_id`/`_bracket_sl_id`) and asserts modify_order shrinks the SL to
    exactly the 0.005 remainder — never leaving it at the overfilling full 0.010.
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT-TP1"})
    strategy.on_order_filled(_fill_event(quantity=0.010, commission=0.002))

    # Arm the production bracket path (as a live kernel would post-_submit_protective_orders).
    strategy._native_bracket_exits = True
    strategy._sim = None
    # Non-None instrument id: the resize guard requires it (only used as a presence
    # gate here — the resize modifies quantity, not price).
    strategy._instrument_id = INSTRUMENT_ID
    strategy._bracket_tp1_id = "CID-EXIT-TP1"
    sl_cid = ClientOrderId("CID-EXIT-SL")
    strategy._bracket_sl_id = sl_cid
    strategy._current_position = SimpleNamespace(
        direction="LONG",
        remaining_pct=100.0,
        tp1_hit=False,
        current_sl=49_000.0,
        tp1_price=51_000.0,
        tp2_price=52_000.0,
        exit_config=SimpleNamespace(tp1_close_pct=50.0),
    )

    # The resting SL is currently sized to the FULL 0.010 entry (pre-TP1). Capture
    # modify_order calls (instance override works on the unregistered strategy, same
    # as the cancel_order stub used by the deferred-leg test).
    fake_sl_order = SimpleNamespace(is_closed=False, quantity=0.010)
    modify_calls: list = []
    strategy.modify_order = (  # type: ignore[assignment]
        lambda order, **kw: modify_calls.append((order, kw))
    )

    def _fake_order(cid):
        # Cython-strict mirror of the real Cache.order (raises on a plain str,
        # cache.pyx:4632) — must never be more permissive than the real
        # dependency (a str-coercing fake hid a production dead-code bug for
        # two full JD rounds).
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Argument 'client_order_id' has incorrect type "
                f"(expected ClientOrderId, got {type(cid).__name__})"
            )
        # TP1 order is fully closed (so the partial-close FINALIZES, not defers);
        # the SL order is the resting full-qty order to be resized.
        if cid.value == "CID-EXIT-SL":
            return fake_sl_order
        return SimpleNamespace(is_closed=True)

    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as cache_prop:
        cache_prop.return_value = SimpleNamespace(order=_fake_order)
        # TP1 reduce_only LIMIT fills 0.005 (50%); tagged take_profit_1 by the bracket path.
        strategy.on_order_filled(_fill_event(
            quantity=0.005, commission=0.001, order_side="SELL",
            client_order_id="CID-EXIT-TP1",
        ))
        # PositionChanged confirms the remainder is 0.005 → resize the SL to it.
        strategy.on_position_changed(SimpleNamespace(
            ts_event=1_773_148_300_000_000_000, position_id="POS-1",
            signed_qty=0.005, avg_px_close=51_000.0, realized_pnl=2.5,
        ))

    assert len(modify_calls) == 1, (
        f"SL must be resized exactly once to the remainder on the TP1 partial; "
        f"got {len(modify_calls)} modify_order call(s): {modify_calls}"
    )
    _order, kw = modify_calls[0]
    assert _order is fake_sl_order
    assert "quantity" in kw, f"resize must modify the SL QUANTITY, got kwargs {kw}"
    assert abs(float(kw["quantity"]) - 0.005) < 1e-9, (
        f"SL must be shrunk to the 0.005 remainder (not left at the full 0.010 that "
        f"overfills and flips into a naked SHORT, mem #2558); got {kw['quantity']}"
    )


def test_position_changed_partial_close_uses_true_position_quantity_not_last_fill_qty() -> None:
    """Regression for engram nautilus/native-ledger/quantity-field-lastqty-ambiguity
    (mem #2496): a real `PositionChanged` carries BOTH `last_qty` (the triggering
    fill's own size) and `quantity` (the position's TRUE remaining size), and they
    differ whenever the partial-close split isn't an exact 50/50. The ledger must
    read `quantity` (position remaining), never `last_qty`, for position events —
    otherwise the remainder leg is booked with the wrong size and BTC quantity
    vanishes from the ledger (non-conservation).

    Entry 0.05 LONG, TP1 partial closes 0.02 (40%), true remainder is 0.03.
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT"})
    strategy.on_order_filled(_fill_event(quantity=0.05, commission=0.01))
    strategy._pending_native_exit_reason = "take_profit_1"
    strategy._pending_native_exit = {
        "intended_price": 83_700.0,
        "exit_price": 83_700.0,
        "intended_time": 1_773_148_250_000_000_000,
        "close_pct": 40.0,
    }
    strategy.on_order_filled(
        _fill_event(
            quantity=0.02,
            commission=0.005,
            order_side="SELL",
            client_order_id="CID-EXIT",
        )
    )

    strategy.on_position_changed(
        SimpleNamespace(
            ts_event=1_773_148_300_000_000_000,
            position_id="POS-1",
            # Real Nautilus PositionChanged: last_qty = the triggering fill's OWN
            # size (0.02, same as the TP1 exit fill above); quantity = the
            # position's TRUE remaining size (0.03). They must NOT be conflated.
            last_qty=0.02,
            quantity=0.03,
            avg_px_close=83_750.0,
            realized_pnl=6.25,
        )
    )

    assert len(strategy.native_trade_history) == 2
    partial_trade = strategy.native_trade_history[0]
    remaining_trade = strategy.native_trade_history[1]

    assert partial_trade["status"] == "CLOSED"
    assert partial_trade["entry_quantity"] == 0.02

    assert remaining_trade["status"] == "OPEN"
    assert remaining_trade["entry_quantity"] == 0.03
    assert remaining_trade["remaining_quantity"] == 0.03

    # Conservation: no BTC quantity may vanish from the booked ledger.
    assert partial_trade["entry_quantity"] + remaining_trade["entry_quantity"] == 0.05


def test_order_filled_still_prefers_last_qty_over_quantity_for_fill_events() -> None:
    """Guard: order-fill events must keep `last_qty` as the primary quantity
    source. A real Nautilus `OrderFilled` has no `quantity` attribute at all, but
    this test defends against a future/mocked event that carries both — the fix
    is event-type-scoped, so `order_filled` must never regress to reading a
    `quantity` attribute first.
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")

    fill_event = _fill_event(quantity=0.10, commission=0.02)
    # Simulate a hypothetical event that also exposes a `quantity` attribute
    # with a DIFFERENT value than `last_qty` — order-fill consumption must not
    # be fooled by it.
    fill_event.quantity = 0.99

    strategy.on_order_filled(fill_event)

    trade = strategy.native_trade_history[0]
    assert trade["entry_quantity"] == 0.10


def test_native_trades_for_metrics_exports_partial_trade_before_final_close() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT-TP1", "CID-EXIT-FINAL"})
    strategy.on_order_filled(_fill_event(quantity=0.20, commission=0.04))
    strategy._pending_native_exit_reason = "take_profit_1"
    strategy._pending_native_exit = {
        "intended_price": 83_700.0,
        "exit_price": 83_700.0,
        "intended_time": 1_773_148_250_000_000_000,
        "close_pct": 50.0,
    }
    strategy.on_order_filled(
        _fill_event(
            quantity=0.10,
            commission=0.02,
            order_side="SELL",
            client_order_id="CID-EXIT-TP1",
        )
    )
    strategy.on_position_changed(
        SimpleNamespace(
            ts_event=1_773_148_300_000_000_000,
            position_id="POS-1",
            signed_qty=0.10,
            avg_px_close=83_750.0,
            realized_pnl=6.25,
        )
    )

    strategy._pending_native_exit_reason = "stop_loss"
    strategy._pending_native_exit = {
        "intended_price": 83_400.0,
        "exit_price": 83_400.0,
        "intended_time": 1_773_148_500_000_000_000,
        "close_pct": 100.0,
    }
    strategy.on_order_filled(
        _fill_event(
            quantity=0.10,
            commission=0.02,
            order_side="SELL",
            client_order_id="CID-EXIT-FINAL",
        )
    )
    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=1_773_148_500_000_000_000,
            position_id="POS-1",
            avg_px_close=83_400.0,
            realized_pnl=-1.0,
        )
    )

    trades = strategy.native_trades_for_metrics()

    assert [trade["exit_reason"] for trade in trades] == ["take_profit_1", "stop_loss"]
    assert [trade["is_partial"] for trade in trades] == [True, False]
    assert [trade["entry_time"] for trade in trades] == [
        1_773_148_200_000_000_000,
        1_773_148_200_000_000_000,
    ]


def test_partial_close_multi_slice_fills_book_delta_not_cumulative_sum() -> None:
    """Regression for nautilus/native-bracket-exits/multislice-pnl-inflation-bug
    (engram mem #2471).

    Reproduces the empirically-confirmed scenario: entry 0.050 BTC, TP1 LIMIT
    reduce_only 0.025 BTC (50%) fills across 9 small slices — realistic because
    the synthetic quote feed (``catalog_helpers.quotes_from_trade_ticks``) sizes
    each QuoteTick to that aggTrade's own size, so a resting LIMIT order fills
    across as many ticks as needed to exhaust its quantity — then the remaining
    0.025 BTC closes fully via SL.

    PRE-FIX: ``_record_native_partial_close`` fired once per SLICE, producing 9
    separate CLOSED "is_partial" rows for TP1 (instead of 1 logical leg), each
    stamped with Nautilus's RAW CUMULATIVE ``Position.realized_pnl`` (1.54 ..
    22.92) instead of a per-leg delta. SUM of realized_pnl across ALL 10 rows
    (9 TP1 slices + final SL row) = +91.22 USDT, vs the TRUE final position PnL
    of -2.75 USDT (~33x, sign-flipped).

    POST-FIX: exactly ONE closed TP1 leg + ONE final SL leg; the SUM of their
    booked realized_pnl equals the true final cumulative PnL (delta-correct).
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update(
        {"CID-ENTRY", "CID-EXIT-TP1", "CID-EXIT-SL"}
    )
    strategy.on_order_filled(_fill_event(quantity=0.050, commission=0.01))

    # Raw cumulative Position.realized_pnl Nautilus reports at each of the 9
    # TP1 slices (from the empirical probe in mem #2471).
    tp1_cumulative_slices = [1.54, 4.46, 7.37, 10.29, 13.20, 16.12, 19.04, 21.95, 22.92]
    slice_qty = 0.025 / len(tp1_cumulative_slices)

    fake_tp1_order = open_order("CID-EXIT-TP1")

    def _fake_order(cid) -> SimpleNamespace:
        # Cython-strict mirror of the REAL `Cache.order`: it only accepts a
        # `ClientOrderId`, and RAISES `TypeError` for a plain `str` (this is the
        # exact defect the Fix-1 follow-up closes — see
        # `test_partial_close_multi_slice_guard_requires_typed_client_order_id`
        # below). A fake cache that silently accepted a `str` here would mask
        # the "guard is dead code in production" regression forever.
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Argument 'client_order_id' has incorrect type "
                f"(expected ClientOrderId, got {type(cid).__name__})"
            )
        # Only the TP1 order is mid-fill; anything else looks fully closed
        # (matches production: a freshly-submitted/unrelated order is not the
        # one being multi-sliced in this scenario).
        return fake_tp1_order if cid.value == "CID-EXIT-TP1" else SimpleNamespace(is_closed=True)

    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as cache_prop:
        cache_prop.return_value = SimpleNamespace(order=_fake_order)

        for i, cum_pnl in enumerate(tp1_cumulative_slices):
            fake_tp1_order.is_closed = i == len(tp1_cumulative_slices) - 1
            # Production re-arms `_pending_native_exit_reason`/`_pending_native_exit`
            # on EVERY slice fill via the bracket-detection block in
            # `on_order_filled` (gated behind `_native_bracket_exits=True`, which
            # this lightweight harness does not exercise directly) — this is what
            # makes N slices of the SAME resting order call
            # `_record_native_partial_close` N times in production instead of
            # once. Mirror that here explicitly so the test reproduces the real
            # multi-call pattern rather than an artifact of a simplified harness.
            strategy._pending_native_exit_reason = "take_profit_1"
            strategy._pending_native_exit = {
                "intended_price": 51_000.0,
                "exit_price": 51_000.0,
                "intended_time": 1_773_148_250_000_000_000,
                "close_pct": 50.0,
            }
            strategy.on_order_filled(
                _fill_event(
                    quantity=slice_qty,
                    commission=0.001,
                    order_side="SELL",
                    client_order_id="CID-EXIT-TP1",
                )
            )
            strategy.on_position_changed(
                SimpleNamespace(
                    ts_event=1_773_148_300_000_000_000 + i,
                    position_id="POS-1",
                    signed_qty=0.025,
                    avg_px_close=51_000.0,
                    realized_pnl=cum_pnl,
                )
            )

        # Contract (a): 9 slices of ONE logical TP1 leg collapse into exactly
        # ONE closed row + ONE remaining OPEN row — NOT 9 closed rows.
        assert len(strategy.native_trade_history) == 2, (
            f"expected 1 closed TP1 leg + 1 remaining OPEN leg from 9 slices of "
            f"the SAME order, got {len(strategy.native_trade_history)} rows: "
            f"{strategy.native_trade_history}"
        )
        tp1_leg = strategy.native_trade_history[0]
        assert tp1_leg["status"] == "CLOSED"
        assert tp1_leg["is_partial"] is True
        # Delta-correct for the FIRST leg of a position: baseline is 0.0, so the
        # booked value is exactly the final slice's cumulative PnL (22.92), never
        # the buggy SUM of all 9 cumulative snapshots.
        assert tp1_leg["realized_pnl"] == tp1_cumulative_slices[-1]

        # Final leg: SL closes the remaining 0.025 BTC fully.
        strategy._pending_native_exit_reason = "stop_loss"
        strategy._pending_native_exit = {
            "intended_price": 49_000.0,
            "exit_price": 49_000.0,
            "intended_time": 1_773_148_500_000_000_000,
            "close_pct": 100.0,
        }
        strategy.on_order_filled(
            _fill_event(
                quantity=0.025,
                commission=0.002,
                order_side="SELL",
                client_order_id="CID-EXIT-SL",
            )
        )
        true_final_cumulative_pnl = -2.75  # empirically confirmed (mem #2471)
        strategy.on_position_closed(
            SimpleNamespace(
                ts_event=1_773_148_500_000_000_000,
                position_id="POS-1",
                avg_px_close=49_000.0,
                realized_pnl=true_final_cumulative_pnl,
            )
        )

    trades = strategy.native_trade_history
    assert len(trades) == 2
    tp1_leg, sl_leg = trades[0], trades[1]
    assert sl_leg["status"] == "CLOSED"

    # Contract (b): SUM of booked realized_pnl across BOTH legs equals the true
    # final position PnL (delta-correct) — pre-fix this summed cumulative
    # snapshots across every slice instead (+91.22 vs -2.75 true).
    total_booked_pnl = tp1_leg["realized_pnl"] + sl_leg["realized_pnl"]
    assert abs(total_booked_pnl - true_final_cumulative_pnl) < 1e-9, (
        f"sum of booked realized_pnl ({total_booked_pnl}) must equal the true "
        f"final position PnL ({true_final_cumulative_pnl}); mem #2471 measured "
        f"+91.22 pre-fix (~33x, sign-flipped)"
    )


def test_deferred_partial_tp1_leg_survives_sibling_sl_full_close() -> None:
    """Regression for nautilus/native-bracket-exits/partial-leg-lost-on-sibling-close
    (engram mem #2493), sibling of the phantom-row Fix A (mem #2483).

    Empirically-dimensioned scenario (real BacktestEngine probe, mem #2493):
    bracket-ON LONG, entry 0.050 BTC. TP1 (reduce_only LIMIT, tp1_close_pct=50)
    PARTIALLY fills across slices but its OWN order never reaches ``is_closed``
    (so ``_record_native_partial_close`` keeps deferring). Price then hits the SL
    (reduce_only STOP_MARKET) which FULLY closes the remainder.

    PRE-FIX: the SL fill lands in ``on_order_filled`` while ``_pending_native_exit``
    still holds the STALE TP1 dict, so the full-close block is skipped and the
    genuine TP1 partial leg is merged into a SINGLE ``stop_loss`` row —
    ``entry_quantity`` never reduced, ``exit_reason="stop_loss"`` only,
    ``is_partial=None``. Aggregate PnL stays correct but per-trade attribution is
    corrupted (measured in the real engine: 1 row -95.4505 vs the true 2 rows
    take_profit_1 +2.10975 & stop_loss -97.56025 summing to the same -95.4505).

    POST-FIX: TWO CLOSED rows — (a) TP1 partial leg (is_partial=True,
    exit_reason=take_profit_1, its OWN filled qty + OWN delta PnL, tp1_hit/
    remaining_pct applied), (b) SL remainder leg (exit_reason=stop_loss, remainder
    qty, its OWN delta PnL). Their realized_pnl sums to the true final position
    PnL, nothing is left OPEN, and no PnL is re-inflated.

    This drives the REAL production ``on_order_filled`` bracket path
    (``_native_bracket_exits=True`` + ``_bracket_tp1_id``/``_bracket_sl_id``),
    exercising the actual fix, not a re-implementation.
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update(
        {"CID-ENTRY", "CID-EXIT-TP1", "CID-EXIT-SL"}
    )
    # Entry with bracket OFF so _submit_protective_orders (kernel-only) is skipped.
    strategy.on_order_filled(_fill_event(quantity=0.050, commission=0.01))

    # Now arm the production bracket path manually (as a live kernel would after
    # _submit_protective_orders): bracket ON, sim disabled, tracked leg ids, and a
    # logical position carrying the exit_config (tp1_close_pct) the block reads.
    strategy._native_bracket_exits = True
    strategy._sim = None
    strategy._bracket_tp1_id = "CID-EXIT-TP1"
    strategy._bracket_sl_id = "CID-EXIT-SL"
    strategy._current_position = SimpleNamespace(
        direction="LONG",
        remaining_pct=100.0,
        tp1_hit=False,
        current_sl=49_000.0,
        tp1_price=51_000.0,
        tp2_price=52_000.0,
        exit_config=SimpleNamespace(tp1_close_pct=50.0),
    )
    # Cancel is pure cleanup here — stub it (unregistered strategy has no kernel).
    strategy.cancel_order = lambda *a, **k: None  # type: ignore[assignment]

    # TP1 order stays mid-fill (never is_closed) so partial-close keeps deferring.
    fake_tp1_order = open_order("CID-EXIT-TP1")

    def _fake_order(cid) -> SimpleNamespace:
        # Cython-strict mirror of the real Cache.order (raises on a plain str).
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Argument 'client_order_id' has incorrect type "
                f"(expected ClientOrderId, got {type(cid).__name__})"
            )
        return fake_tp1_order if cid.value == "CID-EXIT-TP1" else SimpleNamespace(is_closed=True)

    # Cumulative Position.realized_pnl at each TP1 partial slice (first leg → the
    # last value IS the TP1 leg's own delta, baseline 0.0).
    tp1_cumulative_slices = [3.0, 5.0]
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as cache_prop:
        cache_prop.return_value = SimpleNamespace(order=_fake_order)

        for cum_pnl in tp1_cumulative_slices:
            strategy.on_order_filled(
                _fill_event(
                    quantity=0.005,
                    commission=0.001,
                    order_side="SELL",
                    client_order_id="CID-EXIT-TP1",
                )
            )
            strategy.on_position_changed(
                SimpleNamespace(
                    ts_event=1_773_148_300_000_000_000,
                    position_id="POS-1",
                    signed_qty=0.040,
                    avg_px_close=51_000.0,
                    realized_pnl=cum_pnl,
                )
            )

        # Still ONE open row + deferred TP1 (no premature split yet).
        assert len(strategy.native_trade_history) == 1
        assert strategy.native_trade_history[0]["status"] == "OPEN"
        assert strategy._native_last_realized_pnl == 5.0

        # Hold a reference: on_position_closed nulls _current_position, but the
        # tp1_hit/remaining_pct applied by the finalize persist on the object.
        pos_ref = strategy._current_position

        # SL fully closes the remaining 0.040 BTC.
        strategy.on_order_filled(
            _fill_event(
                quantity=0.040,
                commission=0.004,
                order_side="SELL",
                client_order_id="CID-EXIT-SL",
            )
        )
        true_final_cumulative_pnl = -20.0
        strategy.on_position_closed(
            SimpleNamespace(
                ts_event=1_773_148_500_000_000_000,
                position_id="POS-1",
                avg_px_close=49_000.0,
                realized_pnl=true_final_cumulative_pnl,
            )
        )

    trades = strategy.native_trade_history
    # Contract: TWO closed rows, not one merged stop_loss row.
    assert len(trades) == 2, (
        f"expected 2 rows (TP1 partial + SL remainder); pre-fix the deferred TP1 "
        f"leg was lost into a single stop_loss row. Got: {trades}"
    )
    tp1_leg, sl_leg = trades[0], trades[1]

    # (a) TP1 partial leg: own qty + own delta PnL, tp1_hit applied.
    assert tp1_leg["status"] == "CLOSED"
    assert tp1_leg["is_partial"] is True
    assert tp1_leg["exit_reason"] == "take_profit_1"
    assert tp1_leg["entry_quantity"] == 0.010  # two 0.005 TP1 slices accumulated
    assert tp1_leg["realized_pnl"] == 5.0  # _native_last_realized_pnl - 0.0 baseline
    assert pos_ref.tp1_hit is True
    assert pos_ref.remaining_pct == 50.0

    # (b) SL remainder leg: own qty + own delta PnL (full cum minus TP1 leg).
    assert sl_leg["status"] == "CLOSED"
    assert sl_leg["exit_reason"] == "stop_loss"
    assert sl_leg["is_partial"] is not True
    assert sl_leg["entry_quantity"] == 0.040
    assert abs(sl_leg["realized_pnl"] - (-25.0)) < 1e-9

    # No row left OPEN; sum == true Position PnL; no re-inflation.
    assert all(t["status"] == "CLOSED" for t in trades)
    total_booked = tp1_leg["realized_pnl"] + sl_leg["realized_pnl"]
    assert abs(total_booked - true_final_cumulative_pnl) < 1e-9, (
        f"sum of booked realized_pnl ({total_booked}) must equal the true final "
        f"position PnL ({true_final_cumulative_pnl})"
    )


def test_position_closed_exit_time_never_precedes_entry_time() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")
    strategy.on_order_filled(_fill_event(quantity=0.10, commission=0.02))

    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=1,
            position_id="POS-1",
            avg_px_close=83_750.0,
            realized_pnl=-1.0,
        )
    )

    trade = strategy.native_trades_for_metrics()[0]
    assert trade["duration_seconds"] == 0.0
    assert trade["exit_time"] == trade["entry_time"]
