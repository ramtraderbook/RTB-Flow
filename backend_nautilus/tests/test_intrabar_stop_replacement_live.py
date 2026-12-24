"""S12 live intrabar stop replacement: new stop first, old cancelled after ack.

Public callbacks through the in-process venue double from
``test_intrabar_partial_entries`` (real ``YAMLSignalStrategy`` callbacks).
Covers both stop orders triggering, rejected replacement, old stop filling
while the replacement is in flight, position closed meanwhile and a second
resize while one replacement is pending.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from backend_nautilus.tests._t5k_fault_guard import (  # noqa: F401
    _t5k_no_swallowed_protection_faults,
)

from backend_nautilus.tests.test_intrabar_partial_entries import (
    _accepted_stop_quantity,
    _build,
    _place_entry,
    _quote,
    _trade_tick,
)


def _open_position(strat, venue, entry_order, direction, *, live=True):
    strat, venue, instrument = strat, venue, None
    entry = _place_entry(strat, venue, entry_order=entry_order)
    total = float(entry.quantity)
    venue.fill_order(entry, total, 50_000.0, 1500)
    venue.accept_all(1500)
    stops = venue.active_stops()
    assert len(stops) == 1
    return entry, total, stops[0]


def _tp1_partial(strat, venue, total, fraction=0.5, ts=2000):
    tp1 = [o for o in venue.active_tps() if o.tags[0] == "RTB-LEG:take_profit_1"][0]
    qty = round(total * fraction, 3)
    venue.fill_order(tp1, qty, float(tp1.price), ts)
    return tp1, qty


@pytest.mark.parametrize("entry_order", ["market", "limit_ioc", "limit_fok"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_live_tp1_resize_submits_new_stop_before_cancelling_old(
    tmp_path, entry_order, direction,
):
    name = f"s12_new_first_{entry_order}_{direction}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order=entry_order, direction=direction, live=True,
    )
    entry, total, old_stop = _open_position(strat, venue, entry_order, direction)
    old_cid = str(old_stop.client_order_id)
    assert old_stop._accepted and float(old_stop.quantity) == pytest.approx(total)

    _tp1_partial(strat, venue, total, 0.5, 2000)
    open_qty = abs(venue.net)
    assert open_qty == pytest.approx(total * 0.5, abs=1e-9)
    # New stop was submitted BEFORE the old stop was cancelled, and the old
    # stop is still accepted while the replacement is in flight.
    pending_new = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert len(pending_new) == 1, venue.lifecycle
    new_stop = pending_new[0]
    assert float(new_stop.quantity) == pytest.approx(open_qty, abs=1e-9)
    assert old_stop.is_open and old_stop._accepted and not old_stop.is_closed
    assert open_qty <= _accepted_stop_quantity(venue) + 1e-9
    assert old_cid not in venue.cancel_calls, venue.lifecycle

    venue.accept(new_stop, 2100)
    # New acceptance precedes old cancel request; old is canceled afterwards.
    accept_idx = next(
        i for i, ev in enumerate(venue.lifecycle)
        if ev[0] == "accept" and ev[1] == str(new_stop.client_order_id)
    )
    cancel_idx = next(
        i for i, ev in enumerate(venue.lifecycle)
        if ev[0] == "cancel_request" and ev[1] == old_cid
    )
    assert accept_idx < cancel_idx, venue.lifecycle
    assert old_stop.is_closed and old_stop.status.name == "CANCELED"
    assert venue.active_stops() == [new_stop] or new_stop in venue.active_stops()
    assert str(strat._bracket_sl_id) == str(new_stop.client_order_id)
    assert abs(venue.net) <= _accepted_stop_quantity(venue) + 1e-9

    venue.fill_order(new_stop, open_qty, float(new_stop.trigger_price), 3000)
    venue.accept_all(3000)
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    assert strat._current_position is None
    assert strat._native_open_trade is None
    closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
    assert sorted(t["exit_reason"] for t in closed) == ["stop_loss", "take_profit_1"]
    assert sum(float(t["entry_quantity"]) for t in closed) == pytest.approx(total, abs=1e-9)
    assert sum(float(t.get("exit_fill_quantity") or 0.0) for t in closed) == pytest.approx(
        total, abs=1e-9
    )
    assert len(strat.signals) == 1
    assert strat._daily_count.get(name, 0) == 1
    assert not any(o.is_open and not o.is_closed for o in venue.tagged("RTB-LEG:stop_loss"))


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_live_new_stop_rejected_old_stays_protecting(tmp_path, direction):
    name = f"s12_new_rejected_{direction}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order="market", direction=direction, live=True,
    )
    _entry, total, old_stop = _open_position(strat, venue, "market", direction)
    old_cid = str(old_stop.client_order_id)
    _tp1_partial(strat, venue, total, 0.5, 2000)
    pending_new = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert pending_new
    new_stop = pending_new[0]

    venue.reject_order(new_stop, 2100, "venue rejected replacement")
    assert old_stop.is_open and old_stop._accepted and not old_stop.is_closed
    assert old_cid not in venue.cancel_calls
    assert str(strat._bracket_sl_id) == old_cid
    assert abs(venue.net) <= _accepted_stop_quantity(venue) + 1e-9
    assert venue.active_stops() == [old_stop]

    # Old oversized reduce-only stop remains the fallback and closes exactly
    # the open remainder (real-venue reduce-only cap, never a reversal).
    venue.enforce_reduce_only = True
    venue.fill_order(old_stop, float(old_stop.leaves_qty), float(old_stop.trigger_price), 3000)
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    assert strat._current_position is None
    closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
    assert sorted(t["exit_reason"] for t in closed) == ["stop_loss", "take_profit_1"]
    assert not any(o.is_open and not o.is_closed for o in venue.tagged("RTB-LEG:stop_loss"))


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_live_old_stop_fills_while_replacement_in_flight_no_orphan(
    tmp_path, direction,
):
    name = f"s12_old_fill_inflight_{direction}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order="market", direction=direction, live=True,
    )
    _entry, total, old_stop = _open_position(strat, venue, "market", direction)
    _tp1_partial(strat, venue, total, 0.5, 2000)
    pending_new = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert pending_new
    new_stop = pending_new[0]
    assert old_stop.is_open and old_stop._accepted

    venue.fill_order(old_stop, abs(venue.net), float(old_stop.trigger_price), 2200)
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    assert strat._current_position is None
    # The pending replacement must be cancelled (no orphan stop after close).
    assert not new_stop.is_open or new_stop.status.name in ("CANCELED", "REJECTED")
    assert not any(o.is_open and not o.is_closed for o in venue.tagged("RTB-LEG:stop_loss"))
    closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
    assert sorted(t["exit_reason"] for t in closed) == ["stop_loss", "take_profit_1"]
    assert len(strat.signals) == 1


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_live_acceptance_after_position_closed_cancels_replacement_no_orphan(
    tmp_path, direction,
):
    name = f"s12_accept_after_close_{direction}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order="market", direction=direction, live=True,
    )
    _entry, total, old_stop = _open_position(strat, venue, "market", direction)
    _tp1_partial(strat, venue, total, 0.5, 2000)
    pending_new = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert pending_new
    new_stop = pending_new[0]
    # Close the remainder with TP2 while the replacement is still pending.
    tp2 = [o for o in venue.active_tps() if o.tags[0] == "RTB-LEG:take_profit_2"][0]
    venue.fill_order(tp2, abs(venue.net), float(tp2.price), 2300)
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    assert strat._current_position is None
    assert not any(o.is_open and not o.is_closed for o in venue.tagged("RTB-LEG:stop_loss"))
    # A late acceptance of the replacement after flat must not leave an order.
    if not new_stop.is_closed:
        venue.accept(new_stop, 2400)
    assert not new_stop.is_open or new_stop.is_closed, new_stop.status.name
    assert not any(o.is_open and not o.is_closed for o in venue.tagged("RTB-LEG:stop_loss"))
    assert strat._bracket_sl_id is None
    closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
    assert sorted(t["exit_reason"] for t in closed) == ["take_profit_1", "take_profit_2"]


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_live_second_resize_while_replacement_pending_keeps_coverage(tmp_path, direction):
    name = f"s12_second_resize_{direction}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order="market", direction=direction, live=True,
    )
    _entry, total, old_stop = _open_position(strat, venue, "market", direction)
    tp1 = [o for o in venue.active_tps() if o.tags[0] == "RTB-LEG:take_profit_1"][0]
    half = round(total * 0.5, 3)
    quarter = round(total * 0.25, 3)
    # First TP1 slice -> first replacement pending for 0.75 total.
    venue.fill_order(tp1, quarter, float(tp1.price), 2000)
    first_pending = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert len(first_pending) == 1
    new1 = first_pending[0]
    assert float(new1.quantity) == pytest.approx(open_qty := total - quarter, abs=1e-9)
    # Second TP1 slice while new1 is still pending -> target updates, no third
    # stop is submitted yet, old stop still covers the whole open exposure.
    venue.fill_order(tp1, quarter, float(tp1.price), 2050)
    assert len(venue.tagged("RTB-LEG:stop_loss")) == 2
    assert old_stop.is_open and old_stop._accepted
    assert abs(venue.net) <= _accepted_stop_quantity(venue) + 1e-9
    final_open = abs(venue.net)
    assert final_open == pytest.approx(total - half, abs=1e-9)

    # Accepting new1 (0.75) covers the final 0.5 open; old is cancelled then a
    # second replacement for the new 0.5 target is started.
    venue.accept(new1, 2100)
    assert str(strat._bracket_sl_id) == str(new1.client_order_id)
    assert old_stop.is_closed and old_stop.status.name == "CANCELED"
    assert new1._accepted and new1.is_open
    pending2 = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert len(pending2) == 1
    new2 = pending2[0]
    assert float(new2.quantity) == pytest.approx(final_open, abs=1e-9)
    assert abs(venue.net) <= _accepted_stop_quantity(venue) + 1e-9

    venue.accept(new2, 2200)
    assert str(strat._bracket_sl_id) == str(new2.client_order_id)
    assert new1.is_closed and new1.status.name == "CANCELED"
    assert venue.active_stops() == [new2]
    assert float(new2.quantity) == pytest.approx(final_open, abs=1e-9)
    assert _accepted_stop_quantity(venue) == pytest.approx(final_open, abs=1e-9)

    venue.fill_order(new2, final_open, float(new2.trigger_price), 3000)
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
    assert sorted(t["exit_reason"] for t in closed) == ["stop_loss", "take_profit_1"]
    assert sum(float(t.get("exit_fill_quantity") or 0.0) for t in closed) == pytest.approx(
        total, abs=1e-9
    )


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_live_both_stops_trigger_reduce_only_no_reversal_ledger_once(tmp_path, direction):
    name = f"s12_both_stops_{direction}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order="market", direction=direction, live=True,
    )
    _entry, total, old_stop = _open_position(strat, venue, "market", direction)
    # Defer cancel ACK so the old stop remains working while the replacement is accepted.
    venue.auto_cancel_ack = False
    _tp1_partial(strat, venue, total, 0.5, 2000)
    pending_new = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert pending_new
    new_stop = pending_new[0]
    venue.accept(new_stop, 2100)
    assert old_stop.is_open and new_stop.is_open
    assert old_stop._accepted and new_stop._accepted

    # Both reduce-only stops trigger before the old cancel ACK arrives; the
    # venue caps reduce-only to live exposure (no reversal), ledger once.
    venue.enforce_reduce_only = True
    remaining = abs(venue.net)
    first_qty = round(remaining * 0.6, 3)
    second_qty = round(remaining - first_qty, 3)
    venue.fill_order(old_stop, first_qty, float(old_stop.trigger_price), 2200)
    assert abs(venue.net) == pytest.approx(second_qty, abs=1e-9)
    venue.fill_order(new_stop, float(new_stop.leaves_qty), float(new_stop.trigger_price), 2210)
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    assert all(n >= -1e-9 for n in venue.net_history) if direction == "LONG" else all(
        n <= 1e-9 for n in venue.net_history
    )
    closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
    assert sorted(t["exit_reason"] for t in closed) == ["stop_loss", "take_profit_1"]
    stop_rows = [t for t in closed if t["exit_reason"] == "stop_loss"]
    assert len(stop_rows) == 1
    assert float(stop_rows[0].get("exit_fill_quantity") or 0.0) == pytest.approx(
        remaining, abs=1e-9
    )
    assert len(strat.signals) == 1
    assert strat._daily_count.get(name, 0) == 1


def test_real_engine_live_tp1_resize_accepts_new_stop_before_cancelling_old(tmp_path):
    """Real Nautilus BacktestEngine through the same live intrabar callbacks."""
    from backend_nautilus.tests.test_intrabar_evaluation import (
        _cli_stop_orders, _run_cli_batch_engine,
    )

    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, "s12_real_engine_live", mode="interval", direction="LONG",
        specs=[
            (0, 50_000.0, "BUYER"),
            (1_000, 50_000.0, "BUYER"),
            (1_500, 50_000.0, "BUYER"),
            (2_000, 50_260.0, "BUYER"),
            (3_000, 50_260.0, "BUYER"),
        ],
        extras={
            "take_profit": {"type": "rr_ratio", "value": 1.0},
            "take_profit_2": {"type": "rr_ratio", "value": 2.0},
            "exit_config": {
                "trailing": {"enabled": False},
                "tp1_close_pct": 50,
                "context_invalidation": False,
                "max_hold_seconds": 0,
            },
        },
        live_mode=True,
    )
    try:
        stops = _cli_stop_orders(engine)
        assert len(stops) >= 2, [
            (o.client_order_id, o.status.name, float(o.quantity)) for o in stops
        ]
        canceled = [o for o in stops if o.status.name == "CANCELED"]
        live = [o for o in stops if o.status.name in ("ACCEPTED", "FILLED")]
        assert canceled, [(o.status.name, float(o.quantity)) for o in stops]
        assert live, [(o.status.name, float(o.quantity)) for o in stops]
        old = canceled[0]
        new = live[-1]
        accept_events = [
            ev for ev in new.events if type(ev).__name__ == "OrderAccepted"
        ]
        cancel_events = [
            ev for ev in old.events if type(ev).__name__ == "OrderCanceled"
        ]
        assert accept_events and cancel_events
        assert cancel_events[0].ts_event >= accept_events[0].ts_event
        assert float(old.quantity) > float(new.quantity)
    finally:
        engine.dispose()


def test_live_initial_stop_permanent_rejection_bounded_then_closes(
    tmp_path, caplog,
):
    strat, venue, instrument = _build(
        tmp_path, "jd_a3_004_permanent", entry_order="market",
        direction="LONG", live=True,
    )
    entry = _place_entry(strat, venue, entry_order="market")
    total = float(entry.quantity)
    venue.fill_order(entry, total, 50_000.0, 1500)
    assert venue.active_stops()
    with caplog.at_level(logging.WARNING):
        for k in range(80):
            for order in [
                o for o in venue.tagged("RTB-LEG:stop_loss") if not o.is_closed
            ]:
                venue.reject_order(order, 1500 + k * 100, "code=-4045 max stop orders")
            strat.on_quote_tick(_quote(1550 + k * 100, 49_990.0))
            strat.on_trade_tick(_trade_tick(1560 + k * 100, 49_990.0))
    stops = venue.tagged("RTB-LEG:stop_loss")
    assert len(stops) == 4  # initial + 3 bounded retries
    assert len(venue.close_orders) >= 1
    visible = [
        r for r in caplog.records
        if r.levelno >= logging.WARNING and "live intrabar stop" in r.getMessage()
    ]
    assert len(visible) == 1, [r.getMessage() for r in visible]
    assert "closing position at market" in visible[0].getMessage() or (
        "close at market" in visible[0].getMessage()
    )


def test_live_initial_stop_transient_rejection_waits_spacing_and_recovers(tmp_path):
    strat, venue, instrument = _build(
        tmp_path, "jd_a3_004_transient", entry_order="market",
        direction="LONG", live=True,
    )
    entry = _place_entry(strat, venue, entry_order="market")
    total = float(entry.quantity)
    venue.fill_order(entry, total, 50_000.0, 1500)
    first = venue.active_stops()[0]
    venue.reject_order(first, 1600, "code=-1008 transient overload")
    # Before the 1000 ms exchange-time spacing no retry is sent.
    for t in range(1700, 2500, 100):
        strat.on_trade_tick(_trade_tick(t, 50_000.0))
        strat.on_quote_tick(_quote(t + 10, 50_000.0))
    assert len(venue.tagged("RTB-LEG:stop_loss")) == 1
    assert len(venue.close_orders) == 0
    # At/after the spacing the retry submits a covering stop; accepting it heals.
    strat.on_trade_tick(_trade_tick(2600, 50_000.0))
    stops = venue.tagged("RTB-LEG:stop_loss")
    assert len(stops) == 2
    new_stop = stops[-1]
    assert float(new_stop.quantity) == pytest.approx(total, abs=1e-9)
    venue.accept(new_stop, 2700)
    assert _accepted_stop_quantity(venue) == pytest.approx(total, abs=1e-9)
    assert len(venue.close_orders) == 0


@pytest.mark.parametrize("entry_order", ["limit_ioc", "limit_fok"])
def test_live_growth_replacement_rejected_retries_after_spacing(tmp_path, entry_order):
    strat, venue, instrument = _build(
        tmp_path, f"jd_a3_003_growth_{entry_order}",
        entry_order=entry_order, direction="LONG", live=True,
    )
    venue.enforce_reduce_only = True
    entry = _place_entry(strat, venue, entry_order=entry_order)
    total = float(entry.quantity)
    venue.fill_order(entry, 0.03, 50_000.0, 1500)
    venue.accept_all(1500)
    venue.fill_order(entry, round(total - 0.03, 3), 50_000.0, 1510)
    pending = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert len(pending) == 1
    venue.reject_order(pending[0], 1600, "-1008 server overloaded")
    assert _accepted_stop_quantity(venue) == pytest.approx(0.03, abs=1e-9)
    # Before spacing no new order.
    for t in range(1700, 2500, 100):
        strat.on_trade_tick(_trade_tick(t, 50_000.0))
        strat.on_quote_tick(_quote(t + 10, 50_000.0))
    assert len(venue.tagged("RTB-LEG:stop_loss")) == 2  # accepted old + rejected
    assert len(venue.close_orders) == 0
    strat.on_trade_tick(_trade_tick(2600, 50_000.0))
    stops = venue.tagged("RTB-LEG:stop_loss")
    assert len(stops) == 3
    retry = stops[-1]
    assert float(retry.quantity) == pytest.approx(total, abs=1e-9)
    venue.accept(retry, 2700)
    assert _accepted_stop_quantity(venue) == pytest.approx(total, abs=1e-9)
    assert len(venue.close_orders) == 0


def test_live_growth_replacement_rejected_repeatedly_closes_market(tmp_path, caplog):
    strat, venue, instrument = _build(
        tmp_path, "jd_a3_003_growth_exhaust",
        entry_order="limit_ioc", direction="LONG", live=True,
    )
    venue.enforce_reduce_only = True
    entry = _place_entry(strat, venue, entry_order="limit_ioc")
    total = float(entry.quantity)
    venue.fill_order(entry, 0.03, 50_000.0, 1500)
    venue.accept_all(1500)
    venue.fill_order(entry, round(total - 0.03, 3), 50_000.0, 1510)
    now = 1600
    with caplog.at_level(logging.WARNING):
        for _ in range(60):
            pending = [
                o for o in venue.tagged("RTB-LEG:stop_loss")
                if not o.is_closed and not o._accepted
            ]
            for order in pending:
                venue.reject_order(order, now, "code=-4045 max stop orders")
            strat.on_trade_tick(_trade_tick(now + 10, 50_000.0))
            strat.on_quote_tick(_quote(now + 20, 50_000.0))
            now += 100
    assert len(venue.tagged("RTB-LEG:stop_loss")) <= 5  # accepted old + bounded new
    assert len(venue.close_orders) >= 1
    visible = [
        r for r in caplog.records
        if r.levelno >= logging.WARNING and "live intrabar stop" in r.getMessage()
    ]
    assert len(visible) == 1


def test_live_growth_replacement_submit_failure_retries(tmp_path):
    strat, venue, instrument = _build(
        tmp_path, "jd_a3_003_submit_fail",
        entry_order="limit_ioc", direction="LONG", live=True,
    )
    venue.enforce_reduce_only = True
    entry = _place_entry(strat, venue, entry_order="limit_ioc")
    total = float(entry.quantity)
    venue.fill_order(entry, 0.03, 50_000.0, 1500)
    venue.accept_all(1500)
    venue.fail_submit_tags_once.add("RTB-LEG:stop_loss")
    venue.fill_order(entry, round(total - 0.03, 3), 50_000.0, 1510)
    assert _accepted_stop_quantity(venue) == pytest.approx(0.03, abs=1e-9)
    assert len(venue.close_orders) == 0
    # Retry after the 1000 ms spacing succeeds and restores full coverage.
    for t in range(1600, 2600, 100):
        strat.on_trade_tick(_trade_tick(t, 50_000.0))
        strat.on_quote_tick(_quote(t + 10, 50_000.0))
    strat.on_trade_tick(_trade_tick(2610, 50_000.0))
    pending = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert len(pending) == 1
    assert float(pending[0].quantity) == pytest.approx(total, abs=1e-9)
    venue.accept(pending[0], 2700)
    assert _accepted_stop_quantity(venue) == pytest.approx(total, abs=1e-9)
    assert len(venue.close_orders) == 0


def test_live_late_replacement_accept_after_cancelled_cancel_is_cancelled(tmp_path):
    """B3-005: a late-accepted replacement after the close must not stay open."""
    strat, venue, instrument = _build(
        tmp_path, "late_orphan_replacement", entry_order="market",
        direction="LONG", live=True,
    )
    venue.enforce_reduce_only = True
    _entry, total, _old_stop = _open_position(strat, venue, "market", "LONG")
    _tp1_partial(strat, venue, total, 0.5, 2000)
    replacement = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ][0]
    venue.auto_cancel_ack = False
    tp2 = [o for o in venue.active_tps() if o.tags[0] == "RTB-LEG:take_profit_2"][0]
    venue.fill_order(tp2, abs(venue.net), float(tp2.price), 2300)
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    # The venue rejects the cancel of the not-yet-accepted replacement
    # ("Unknown order sent"), then accepts the replacement late while flat.
    for order in list(venue.pending_cancels):
        if order is replacement:
            venue.pending_cancels.remove(order)
            order.is_pending_cancel = False
            strat.on_order_cancel_rejected(SimpleNamespace(
                client_order_id=order.client_order_id,
                reason="Unknown order sent",
                ts_event=venue._now_ns(2310),
            ))
        else:
            venue.ack_cancel(order, 2310)
    cancel_calls_before = len(venue.cancel_calls)
    venue.accept(replacement, 2320)
    assert (
        len(venue.cancel_calls) > cancel_calls_before
        or replacement.is_pending_cancel
        or replacement.is_closed
    ), "late-accepted replacement was left as an orphan"
    for order in list(venue.pending_cancels):
        if order is replacement:
            venue.ack_cancel(order, 2330)
    venue.auto_cancel_ack = True
    assert replacement.is_closed and not replacement.is_open
    assert not any(
        o.is_open and not o.is_closed for o in venue.tagged("RTB-LEG:stop_loss")
    )
    # The venue is clean, so a new entry is no longer blocked.
    for strategy in strat._strategies.values():
        strategy.cooldown_seconds = 0
    strat._bridge._adapter.set("ohlcv_close", 50_001.0)
    strat.on_trade_tick(_trade_tick(4000, 50_001.0))
    strat.on_trade_tick(_trade_tick(4010, 50_001.0))
    entries = venue.tagged("RTB-LEG:entry")
    assert len(entries) == 2, [(o.status.name, float(o.quantity)) for o in entries]


# ─────────────────────────────────────────────────────────────────────────────
# Partial target fills never count as a full close in flight (S6 rule).
# ─────────────────────────────────────────────────────────────────────────────

def _open_grown_position_with_rejected_growth(strat, venue, entry_order, target_tag):
    entry = _place_entry(strat, venue, entry_order=entry_order)
    total = float(entry.quantity)
    assert total == pytest.approx(0.1, abs=1e-9)
    venue.fill_order(entry, 0.04, 50_000.0, 1500)
    if entry_order == "market":
        # MARKET initially sizes its stop to the full intended order qty.
        venue.accept_all(1500)
        assert _accepted_stop_quantity(venue) == pytest.approx(total, abs=1e-9)
        # A partial target shrinks open exposure to 0.03, so the accepted stop
        # must be resized down to 0.03 before a later entry slice grows it.
        target = [
            o for o in venue.active_tps() if o.tags[0] == target_tag
        ][0]
        venue.fill_order(target, 0.01, float(target.price), 1550)
        pending = [
            o for o in venue.tagged("RTB-LEG:stop_loss")
            if not o.is_closed and not o._accepted
        ]
        assert len(pending) == 1, venue.lifecycle
        assert float(pending[0].quantity) == pytest.approx(0.03, abs=1e-9)
        venue.accept(pending[0], 1560)
        assert _accepted_stop_quantity(venue) == pytest.approx(0.03, abs=1e-9)
        accepted_stop_qty = 0.03
        entry_ts = 1570
    else:
        venue.accept_all(1500)
        assert _accepted_stop_quantity(venue) == pytest.approx(0.04, abs=1e-9)
        accepted_stop_qty = 0.04
        entry_ts = 1510
    venue.fill_order(entry, round(total - 0.04, 3), 50_000.0, entry_ts)
    open_before_target = total - (0.01 if entry_order == "market" else 0.0)
    pending = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert len(pending) == 1, venue.lifecycle
    assert float(pending[0].quantity) == pytest.approx(open_before_target, abs=1e-9)
    growth_reject_ts = entry_ts + 70
    venue.reject_order(pending[0], growth_reject_ts, "growth replacement rejected")
    assert _accepted_stop_quantity(venue) == pytest.approx(
        accepted_stop_qty, abs=1e-9,
    )
    return entry, total, open_before_target, growth_reject_ts, accepted_stop_qty

@pytest.mark.parametrize("entry_order", ["market", "limit_ioc", "limit_fok"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("tp1_close_pct,target_tag", [
    (100.0, "RTB-LEG:take_profit_1"),
    (50.0, "RTB-LEG:take_profit_1"),
    (50.0, "RTB-LEG:take_profit_2"),
])
def test_live_partial_target_fill_keeps_replacement_accepted_covering(
    tmp_path, entry_order, direction, tp1_close_pct, target_tag,
):
    name = f"partial_target_accept_{entry_order}_{direction}_{int(tp1_close_pct)}_{target_tag[-2:]}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order=entry_order, direction=direction,
        live=True, tp1_close_pct=tp1_close_pct,
    )
    venue.enforce_reduce_only = True
    _entry, total, open_before_target, last_ts, accepted_before = (
        _open_grown_position_with_rejected_growth(
            strat, venue, entry_order, target_tag,
        )
    )
    target = [
        o for o in venue.active_tps() if o.tags[0] == target_tag
    ]
    assert len(target) == 1
    target = target[0]
    fill_ts = last_ts + 100
    venue.fill_order(target, 0.01, float(target.price), fill_ts)
    sign = 1.0 if direction == "LONG" else -1.0
    open_qty = open_before_target - 0.01
    assert venue.net == pytest.approx(sign * open_qty, abs=1e-9)
    pending = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert len(pending) == 1, venue.lifecycle
    replacement = pending[0]
    assert float(replacement.quantity) == pytest.approx(open_qty, abs=1e-9)
    # Delayed acceptance must install and keep the covering replacement.
    venue.accept(replacement, fill_ts + 100)
    assert replacement._accepted and replacement.is_open and not replacement.is_closed
    assert str(strat._bracket_sl_id) == str(replacement.client_order_id)
    assert _accepted_stop_quantity(venue) == pytest.approx(open_qty, abs=1e-9)
    old = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if o._accepted and o.is_closed and o is not replacement
    ]
    assert old and all(o.status.name == "CANCELED" for o in old)
    assert venue.close_orders == []
    # The covering stop closes exactly the remainder with no reversal.
    venue.fill_order(replacement, open_qty, float(replacement.trigger_price), fill_ts + 500)
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    if direction == "LONG":
        assert all(n >= -1e-9 for n in venue.net_history)
    else:
        assert all(n <= 1e-9 for n in venue.net_history)
    assert len(strat.signals) == 1
    assert strat._daily_count.get(name, 0) == 1


@pytest.mark.parametrize("entry_order", ["market", "limit_ioc", "limit_fok"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("tp1_close_pct,target_tag", [
    (100.0, "RTB-LEG:take_profit_1"),
    (50.0, "RTB-LEG:take_profit_1"),
    (50.0, "RTB-LEG:take_profit_2"),
])
def test_live_partial_target_fill_retries_rejected_replacement(
    tmp_path, entry_order, direction, tp1_close_pct, target_tag,
):
    name = f"partial_target_retry_{entry_order}_{direction}_{int(tp1_close_pct)}_{target_tag[-2:]}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order=entry_order, direction=direction,
        live=True, tp1_close_pct=tp1_close_pct,
    )
    venue.enforce_reduce_only = True
    _entry, total, open_before_target, last_ts, accepted_before = (
        _open_grown_position_with_rejected_growth(
            strat, venue, entry_order, target_tag,
        )
    )
    target = [
        o for o in venue.active_tps() if o.tags[0] == target_tag
    ][0]
    fill_ts = last_ts + 100
    venue.fill_order(target, 0.01, float(target.price), fill_ts)
    pending = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert len(pending) == 1
    reject_ts = fill_ts + 100
    venue.reject_order(pending[0], reject_ts, "resize replacement rejected")
    assert _accepted_stop_quantity(venue) == pytest.approx(
        accepted_before, abs=1e-9,
    )
    retry_due = reject_ts + 1000
    for t in range(reject_ts + 100, retry_due, 100):
        strat.on_trade_tick(_trade_tick(t, 50_000.0))
        strat.on_quote_tick(_quote(t + 5, 50_000.0))
    assert not any(
        not o.is_closed and not o._accepted
        for o in venue.tagged("RTB-LEG:stop_loss")
    ), venue.lifecycle
    strat.on_trade_tick(_trade_tick(retry_due, 50_000.0))
    strat.on_quote_tick(_quote(retry_due + 5, 50_000.0))
    pending = [
        o for o in venue.tagged("RTB-LEG:stop_loss")
        if not o.is_closed and not o._accepted
    ]
    assert len(pending) == 1, venue.lifecycle
    retry = pending[0]
    open_qty = open_before_target - 0.01
    assert float(retry.quantity) == pytest.approx(open_qty, abs=1e-9)
    venue.accept(retry, retry_due + 100)
    assert str(strat._bracket_sl_id) == str(retry.client_order_id)
    assert _accepted_stop_quantity(venue) == pytest.approx(open_qty, abs=1e-9)
    assert venue.close_orders == []
