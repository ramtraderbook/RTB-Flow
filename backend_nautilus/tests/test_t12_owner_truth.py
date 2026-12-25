"""T12 (S6/S12/S20): owner truth is cache net + working entries, never a flag.

LONG and SHORT: an entry fill whose belief flag was cleared by another event,
an entry expiry while real exposure exists, and a second entry fill while a
position is open are all protected or closed on the next event.
"""
from __future__ import annotations

import pytest

from backend_nautilus.tests._t5k_fault_guard import (  # noqa: F401
    _t5k_no_swallowed_protection_faults,
)
from backend_nautilus.tests import test_intrabar_partial_entries as H


def _reduce_covers(venue):
    out = []
    for order in venue.orders_open():
        if not getattr(order, "is_reduce_only", False):
            continue
        if any("take_profit" in str(t) for t in (order.tags or ())):
            continue
        if float(order.leaves_qty) > 1e-12:
            out.append(order)
    return out


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("entry_order", ["market", "limit_ioc"])
def test_entry_fill_with_belief_flag_cleared_is_covered_next_event(
    tmp_path, direction, entry_order,
):
    strat, venue, instrument = H._build(
        tmp_path, f"t12_belief_{direction}_{entry_order}",
        entry_order=entry_order, direction=direction, live=True,
    )
    entry = H._place_entry(strat, venue, entry_order=entry_order)
    # An earlier event cleared the strategy belief while this entry was pending.
    strat._current_position = None
    strat._native_open_trade = None
    strat._open_native_position_id = None
    venue.fill_order(entry, float(entry.quantity), 50_000.0, 1_500)
    venue.accept_all(1_600)
    strat.on_trade_tick(H._trade_tick(1_610, 50_000.0))
    assert abs(venue.net) > 1e-9
    covers = _reduce_covers(venue)
    assert covers, "cached position left with no protection or close"
    assert sum(float(o.leaves_qty) for o in covers) + 1e-9 >= abs(venue.net)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_expired_entry_with_real_exposure_keeps_belief_and_stop(
    tmp_path, direction,
):
    strat, venue, instrument = H._build(
        tmp_path, f"t12_expire_{direction}",
        entry_order="market", direction=direction, live=True,
    )
    entry = H._place_entry(strat, venue, entry_order="market")
    total = float(entry.quantity)
    venue.fill_order(entry, total, 50_000.0, 1_500)
    venue.accept_all(1_600)
    assert strat._current_position is not None
    assert venue.active_stops()
    side = entry.side
    second = venue.factory.market(
        instrument_id=instrument.id,
        order_side=side,
        quantity=instrument.make_qty(0.05),
        tags=["RTB-LEG:entry"],
    )
    venue.submit_order(second)
    venue.accept(second, 2_000)
    strat._pending_native_entry = {
        "client_order_id": str(second.client_order_id),
        "intended_quantity": 0.05,
    }
    venue.expire_order(second, 2_100)
    assert strat._current_position is not None, "exposure vanished with entry expiry"
    stops = venue.active_stops()
    assert stops
    assert sum(float(o.leaves_qty) for o in stops) + 1e-9 >= abs(venue.net)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_second_entry_fill_while_open_is_not_booked_as_exit(
    tmp_path, direction,
):
    strat, venue, instrument = H._build(
        tmp_path, f"t12_second_{direction}",
        entry_order="market", direction=direction, live=True,
    )
    entry = H._place_entry(strat, venue, entry_order="market")
    total = float(entry.quantity)
    venue.fill_order(entry, total, 50_000.0, 1_500)
    venue.accept_all(1_600)
    assert venue.active_stops()
    second = venue.factory.market(
        instrument_id=instrument.id,
        order_side=entry.side,
        quantity=instrument.make_qty(0.05),
        tags=["RTB-LEG:entry"],
    )
    venue.submit_order(second)
    venue.accept(second, 2_000)
    venue.fill_order(second, 0.05, 50_000.0, 2_100)
    assert abs(venue.net) == pytest.approx(total + 0.05, abs=1e-9)
    assert not venue.tagged("RTB-LEG:flatten_overfill"), (
        "entry fill was misclassified as an exit and triggered overfill flatten"
    )
    covers = _reduce_covers(venue)
    assert covers
    assert sum(float(o.leaves_qty) for o in covers) + 1e-9 >= abs(venue.net)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_targets_never_exceed_open_quantity_after_entry_rounding(
    tmp_path, direction,
):
    strat, venue, instrument = H._build(
        tmp_path, f"t12_targets_{direction}",
        entry_order="market", direction=direction, live=True,
        entry_qty_override=0.099,
    )
    entry = H._place_entry(strat, venue, entry_order="market")
    venue.fill_order(entry, 0.099, 50_000.0, 1_500)
    venue.accept_all(1_600)
    assert abs(venue.net) == pytest.approx(0.099, abs=1e-9)
    tps = [
        o for o in venue.orders()
        if o.is_open and not o.is_closed
        and any("take_profit" in str(t) for t in (o.tags or ()))
    ]
    assert tps
    assert sum(float(o.leaves_qty) for o in tps) <= abs(venue.net) + 1e-9


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_late_reduce_only_fill_of_previous_episode_is_booked_on_open_trade(
    tmp_path, direction,
):
    from backend_nautilus.signals.exit_manager import ExitSignal

    strat, venue, instrument = H._build(
        tmp_path, f"t12_late_exit_{direction}",
        entry_order="market", direction=direction, live=True,
    )
    first = H._place_entry(strat, venue, entry_order="market")
    venue.fill_order(first, float(first.quantity), 50_000.0, 1_500)
    venue.accept_all(1_600)
    stop1 = venue.active_stops()[0]
    strat._submit_native_exit(
        ExitSignal("max_hold_time", 50_000.0), 50_000.0, H._BASE_MS + 1_700,
    )
    venue.accept_all(1_710)
    old_close = venue.close_orders[-1]
    # The stop closes the first episode first; the old close stays live.
    venue.fill_order(stop1, float(stop1.leaves_qty),
                     float(stop1.trigger_price), 1_800)
    assert abs(venue.net) < 1e-9
    strat._last_signal_time.clear()
    strat._bridge._adapter.set("ohlcv_close", 50_002.0)
    second = H._place_entry(
        strat, venue, entry_order="market", price=50_002.0,
        decision_ms=2_000, flush_ms=2_010,
    )
    venue.fill_order(second, float(second.quantity), 50_002.0, 2_500)
    venue.accept_all(2_600)
    assert abs(venue.net) == pytest.approx(0.1, abs=1e-9)
    # The old reduce-only close now fills against the new open position.
    venue.fill_order(old_close, float(old_close.quantity), 50_000.0, 2_700)
    assert abs(venue.net) < 1e-9
    assert not venue.tagged("RTB-LEG:reconcile_stale_fill")
    rows = [r for r in strat.native_trade_history if r.get("status") == "CLOSED"]
    assert len(rows) == 2
    assert sum(float(r["entry_quantity"]) for r in rows) == pytest.approx(0.2, abs=1e-9)
    assert sum(float(r.get("exit_fill_quantity") or 0.0) for r in rows) == pytest.approx(0.2, abs=1e-9)
    assert sum(float(r.get("entry_fee") or 0.0) + float(r.get("exit_fee") or 0.0) for r in rows) == pytest.approx(
        sum(f["commission"] for f in venue.fills), abs=1e-6,
    )


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_truth_close_never_stacks_on_a_live_market_close(tmp_path, direction):
    """Mutation: truth close stacks on a live close (S19/S20)."""
    from backend_nautilus.signals.exit_manager import ExitSignal

    strat, venue, instrument = H._build(
        tmp_path, f"t12_truth_stack_{direction}",
        entry_order="market", direction=direction, live=True,
    )
    entry = H._place_entry(strat, venue, entry_order="market")
    venue.fill_order(entry, float(entry.quantity), 50_000.0, 1_500)
    venue.accept_all(1_600)
    strat._submit_native_exit(
        ExitSignal("max_hold_time", 50_000.0), 50_000.0, H._BASE_MS + 1_700,
    )
    venue.accept_all(1_710)
    closes_before = len(venue.close_orders)
    assert closes_before == 1 and venue.close_orders[-1].is_open
    owner = strat._protection_owner()
    now = float(H._BASE_MS + 4_000)
    submitted = owner._truth_close(now, 0.1, 0.1, "test live close stack")
    assert submitted is False
    assert len(venue.close_orders) == closes_before
    assert not venue.tagged("RTB-LEG:truth_close")


def test_bounded_target_qty_never_rounds_above_the_cap(tmp_path):
    """Mutation: targets rounded up again (S6/S12)."""
    strat, venue, instrument = H._build(
        tmp_path, "t12_target_round_up", entry_order="market",
        direction="LONG", live=True,
    )
    owner = strat._protection_owner()
    qty = owner._bounded_target_qty(0.0496, 0.0496, instrument)
    assert qty is None or float(qty) <= 0.0496 + 1e-12, float(qty)
