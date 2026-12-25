"""T11 (S20, S6, S12): one booking per venue fill and one pending/live stop.

X3a pending stops count before a forced retry; X3b a -2011 cancel rejection
never queries the order in a way that books an inferred fill; X3c a synthetic
ALGO FINISHED fill and the real trades that follow are booked once in total;
and the suite's double really delivers finished_first/expired differently.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_intrabar_partial_entries as H

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _events_for_trigger(tmp_path, trig, direction="LONG"):
    s, v = D.make(tmp_path, direction, trig=trig)
    events = []
    original_ws = v.ws

    def recording_ws(message, dt=1):
        events.append((
            v.t + dt, message.get("e"), message["o"].get("x"),
            message["o"].get("X"), message["o"].get("l"),
            str(message["o"].get("c") or message["o"].get("caid") or ""),
        ))
        return original_ws(message, dt)

    v.ws = recording_ws
    D.enter(s, v)
    D.run(s, v, v.t, 3_000, 50_000.0, 20)
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    v.pump()
    events.clear()
    v.price(50_000.0 - (1 if direction == "LONG" else -1) * 300.0)
    D.run(s, v, v.t, 4_500, 50_000.0 - (1 if direction == "LONG" else -1) * 300.0, 20)
    return s, v, events


def test_suite_double_delivers_finished_first_and_expired_differently(tmp_path):
    _, _, finished = _events_for_trigger(tmp_path, "finished_first")
    _, _, trades = _events_for_trigger(tmp_path, "trades_first")
    _, v_expired, expired = _events_for_trigger(tmp_path, "expired")
    fin_time = next(e[0] for e in finished if e[3] == "FINISHED")
    first_trade = next(e[0] for e in finished if e[2] == "TRADE")
    assert fin_time < first_trade, finished
    trade_time = next(e[0] for e in trades if e[2] == "TRADE")
    tr_fin_time = next(e[0] for e in trades if e[3] == "FINISHED")
    assert trade_time < tr_fin_time, trades
    assert fin_time != tr_fin_time
    expired_stop = next(e for e in expired if e[3] == "EXPIRED")
    assert not any(
        e[2] == "TRADE" and e[5] == expired_stop[5] for e in expired
    )


@DIRS
def test_finished_before_trades_books_the_stop_fill_once(tmp_path, direction):
    s, v = D.make(
        tmp_path, direction, trig="finished_first",
        stop=lambda q: [(4, round(q * 0.4, 3)), (30, round(q - round(q * 0.4, 3), 3))],
    )
    D.enter(s, v)
    D.run(s, v, v.t, 3_000, 50_000.0, 20)
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    sign = 1 if direction == "LONG" else -1
    D.run(s, v, v.t, 8_000, 50_000.0 - sign * 300.0, 20)
    D.run(s, v, v.t, 12_000, 50_000.0, 100)
    assert v.pos == 0
    cache_order = v.cache.order(ClientOrderId(stop["c"]))
    assert float(cache_order.filled_qty) == pytest.approx(stop["z"])
    assert not D.problems(s, v)


@DIRS
def test_finished_before_trades_with_stop_larger_than_executed_books_once(
    tmp_path, direction,
):
    s, v = D.make(
        tmp_path, direction, trig="finished_first",
        tp=50.0,
        stop=lambda q: [(4, round(q * 0.4, 3)), (30, round(q - round(q * 0.4, 3), 3))],
    )
    D.enter(s, v)
    D.run(s, v, v.t, 3_000, 50_000.0, 20)
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    assert float(stop["q"]) == pytest.approx(0.1)
    sign = 1 if direction == "LONG" else -1
    # TP1 fills half the position and the stop triggers in the same instant:
    # the venue can only execute the remaining 0.05 although the algo stop
    # quantity is 0.1 (FINISHED reports q=0.1, aq=0.05).
    target = next(
        o for o in v.o.values()
        if o["k"] == "LIMIT" and o["r"] and o["live"]
    )

    def half_and_trigger():
        v.fill(target, 0.05)
        v.price(50_000.0 - sign * 300.0)
    v.at(3_500 - v.t, half_and_trigger)
    D.run(s, v, v.t, 8_000, 50_000.0, 20)
    D.run(s, v, v.t, 12_000, 50_000.0, 100)
    assert v.pos == 0
    assert stop["z"] == pytest.approx(0.05)
    # Only the 0.05 executable quantity was booked.
    cache_order = v.cache.order(ClientOrderId(stop["c"]))
    assert float(cache_order.filled_qty) == pytest.approx(0.05)
    trade_ids = [
        str(e.trade_id) for e in cache_order.events if hasattr(e, "trade_id")
    ]
    assert len(trade_ids) == len(set(trade_ids))
    assert not D.problems(s, v)


def test_pending_stop_counts_before_a_forced_retry_trade_then_quote_sends_one(
    tmp_path,
):
    s, v, entry = (lambda b: (b[0], b[1], b[2]))(
        H._build(tmp_path, "t11_pending", entry_order="limit_ioc",
                 direction="LONG", live=True, tp1_close_pct=50.0),
    )
    v.enforce_reduce_only = True
    entry = H._place_entry(s, v, entry_order="limit_ioc")
    v.fill_order(entry, 0.1, 50_000.0, 1500)
    v.accept_all(1500)
    stop = v.active_stops()[0]
    v.accept(stop, 1510)
    # Expire the accepted stop; close and stop retries are rejected with -2021
    # while the price is beyond the stop, arming the forced-retry path.
    v.expire_order(stop, 1600)
    beyond = 49_600.0
    s.on_trade_tick(H._trade_tick(1610, beyond))
    s.on_quote_tick(H._quote(1611, beyond))
    for o in [o for o in v.close_orders if not o.is_closed]:
        v.reject_order(o, 1610, '{"code":-1008,"msg":"overloaded"}')
    for o in [o for o in v.active_stops() if not o._accepted]:
        v.reject_order(o, 1610, '{"code":-2021,"msg":"was in the market"}')
    v.accept_all(1610)
    owner = s._protection_owner()
    assert owner.stop_beyond_rejected is True, v.lifecycle[-8:]
    # Isolate the stop retry from the scheduled close retry.
    owner.close_retry_at_ms = (H._BASE_MS + 100_000)
    before = len(v.tagged("RTB-LEG:stop_loss"))
    safe = 50_000.0
    # Retry slot becomes due on a trade tick (price back on the safe side):
    # it submits one stop; the next quote must not submit a second while the
    # first is still pending.
    t = 2_600
    while len(v.tagged("RTB-LEG:stop_loss")) == before and t < 6_000:
        s.on_trade_tick(H._trade_tick(t, safe))
        t += 10
    submitted = v.tagged("RTB-LEG:stop_loss")[before:]
    assert len(submitted) == 1, v.lifecycle[-8:]
    pending_after = [o for o in v.active_stops() if not o._accepted]
    assert pending_after, v.lifecycle[-8:]
    # The next quote has a safe price and the stop_beyond_rejected flag is
    # still set: the pending stop must count, so no second stop is sent.
    s.on_quote_tick(H._quote(t + 1, safe))
    assert len(v.tagged("RTB-LEG:stop_loss")) == before + 1, v.lifecycle[-8:]
    assert len([o for o in v.active_stops() if not o._accepted]) == 1


@DIRS
def test_cancel_rejected_2011_never_queries_the_order_for_an_inferred_fill(
    tmp_path, direction,
):
    s, v, _ = H._build(
        tmp_path, f"t11_2011_{direction}", entry_order="limit_ioc",
        direction=direction, live=True, tp1_close_pct=50.0,
    )
    v.enforce_reduce_only = True
    entry = H._place_entry(s, v, entry_order="limit_ioc")
    v.fill_order(entry, 0.1, 50_000.0, 1500)
    v.accept_all(1500)
    stop = v.active_stops()[0]
    v.accept(stop, 1510)
    calls = []
    s.query_order = lambda order: calls.append(order)
    s.on_order_cancel_rejected(SimpleNamespace(
        client_order_id=stop.client_order_id,
        reason="-2011 Unknown order sent.",
        ts_event=(H._BASE_MS + 1520) * 1_000_000,
    ))
    # The -2011 cancels the local stop tracking; it must not query the order
    # (the detection pass resolves a lost report from the venue).
    assert calls == []
    owner = s._protection_owner()
    assert str(stop.client_order_id) not in owner.stop_ids
    # No inferred fill was created from a single-order query.
    assert float(stop.filled_qty) == 0.0


@DIRS
def test_finished_before_trades_is_held_for_the_hold_window(tmp_path, direction):
    """Mutation: client no hold.

    The FINISHED report of a triggered stop arrives before its real trades:
    the client must hold it (no synthetic fill yet) and release it only after
    the hold, booking the stop fill once.
    """
    s, v = D.make(tmp_path, direction)
    D.enter(s, v)
    D.run(s, v, v.t, 2_600, 50_000.0, 50)
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    sign = 1 if direction == "LONG" else -1
    v.drop = lambda m: m["e"] == "ORDER_TRADE_UPDATE" and m["o"]["x"] == "TRADE"
    v.price(50_000.0 - sign * 300.0)
    D.run(s, v, v.t, 2_700, 50_000.0 - sign * 300.0, 20)
    v.pump()
    assert stop["c"] in v.client.rtb_held_finished_ids()
    cache_order = v.cache.order(ClientOrderId(stop["c"]))
    assert cache_order.is_open
    assert float(cache_order.filled_qty) == 0.0
    D.run(s, v, v.t, v.t + 1_200, 50_000.0 - sign * 300.0, 100)
    for _ in range(5):
        v.pump()
    cache_order = v.cache.order(ClientOrderId(stop["c"]))
    assert not cache_order.is_open
    assert float(cache_order.filled_qty) == pytest.approx(0.1, abs=1e-9)
    assert not v.client.rtb_held_finished_ids()


@DIRS
def test_later_real_fills_after_the_synthetic_algo_fill_are_ignored(
    tmp_path, direction,
):
    """Mutation: later real fills not ignored.

    A synthetic ALGO fill books a partial stop quantity and the order stays
    open; a real trade for that same order that arrives later describes the
    quantity already booked and must not book it again.
    """
    from nautilus_trader.model.enums import LiquiditySide
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Money

    s, v = D.make(tmp_path, direction)
    D.enter(s, v)
    D.run(s, v, v.t, 2_600, 50_000.0, 50)
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    cache_order = v.cache.order(ClientOrderId(stop["c"]))
    client, instrument = v.client, v.inst

    def fill(trade_id, qty):
        client.generate_order_filled(
            strategy_id=cache_order.strategy_id,
            instrument_id=cache_order.instrument_id,
            client_order_id=cache_order.client_order_id,
            venue_order_id=cache_order.venue_order_id,
            venue_position_id=None,
            trade_id=TradeId(trade_id),
            order_side=cache_order.side,
            order_type=cache_order.order_type,
            last_qty=instrument.make_qty(qty),
            last_px=instrument.make_price(50_000.0),
            quote_currency=instrument.quote_currency,
            commission=Money(0, instrument.quote_currency),
            liquidity_side=LiquiditySide.TAKER,
            ts_event=(D.B + v.t + 1_000) * 1_000_000,
        )
        v.pump()

    fill("ALGO-999", 0.05)
    cache_order = v.cache.order(ClientOrderId(stop["c"]))
    assert float(cache_order.filled_qty) == pytest.approx(0.05, abs=1e-9)
    assert cache_order.is_open
    trade_ids_before = [
        str(e.trade_id) for e in cache_order.events if hasattr(e, "trade_id")
    ]
    fill("42", 0.05)
    cache_order = v.cache.order(ClientOrderId(stop["c"]))
    trade_ids_after = [
        str(e.trade_id) for e in cache_order.events if hasattr(e, "trade_id")
    ]
    assert float(cache_order.filled_qty) == pytest.approx(0.05, abs=1e-9)
    assert trade_ids_after == trade_ids_before
    assert not D.EXQ
    assert not v.exc
