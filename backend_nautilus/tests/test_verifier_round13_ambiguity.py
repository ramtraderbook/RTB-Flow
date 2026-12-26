"""S6/S19/S24: no synthetic ownership on an ambiguous own entry."""
from __future__ import annotations

import pytest
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8


@pytest.mark.parametrize('direction', ['LONG', 'SHORT'])
def test_ambiguous_entry_gets_stop_but_no_close_or_booking_until_proved(tmp_path, direction):
    s, v = R8._make(tmp_path, direction, cool=10**7)
    m = s._live_mass_status_reconciler
    m._exposure_interval_ms = 5000.0
    queries = []
    original_query = v.query_order
    original_all = v.query_all_orders
    async def unavailable(*args, **kwargs):
        queries.append(v.t)
        raise D.err(-1008, 'order endpoint temporarily unavailable')
    v.query_order = unavailable
    v.query_all_orders = unavailable
    # Complete account/position/trade queries still work. Only the identity
    # lookup and the first order's user-stream reports are unavailable.
    v.drop = lambda msg: msg.get('e') == 'ORDER_TRADE_UPDATE' and not msg.get('o', {}).get('R')
    m.request_read()
    D.enter(s, v)
    R8._run(s, v, v.t + 25_000)
    expected = .1 if direction == 'LONG' else -.1
    stop_side = 'SELL' if expected > 0 else 'BUY'
    stop_qty = sum(o['q'] - o['z'] for o in v.o.values()
                   if o.get('algo') and o['live'] and not o.get('oid') and o['S'] == stop_side)
    print('ambiguous-entry', direction, 'venue/cache', v.pos, float(v.pf.net_position(v.inst.id)),
          'stop-qty', stop_qty, 'entry-hold', m.entry_hold_reason(),
          'close-orders', v.req['close'], 'lookups', len(queries), flush=True)
    print("provisional cached stops", [(str(o.client_order_id), str(o.status),
           [(type(e).__name__, getattr(e, "reason", None)) for e in o.events])
           for o in v.cache.orders() if "STOP" in getattr(o.order_type, "name", str(o.order_type))],
          "provisional id", getattr(m, "_provisional_identity_cid", None),
          "venue stop calls", v.req["stop"], flush=True)
    assert v.pos == pytest.approx(expected)
    assert queries
    assert m.entry_hold_reason()
    assert v.req['close'] == 0
    assert not [r for r in s.native_trade_history if r.get('status') == 'CLOSED']
    assert abs(float(v.pf.net_position(v.inst.id))) <= 1e-9
    assert stop_qty >= abs(expected) - 1e-9
    live_stops = [o for o in v.o.values() if o.get('algo') and o['live'] and not o.get('oid')]
    assert len(live_stops) == 1 and live_stops[0]['r'] and live_stops[0]['S'] == stop_side
    assert v.req['target'] == 0
    v.query_order = original_query
    v.query_all_orders = original_all
    v.drop = None
    R8._run(s, v, v.t + 30_000)
    assert v.pos == pytest.approx(expected)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(expected)
    assert not m.entry_hold_reason()
    assert v.req['close'] == 0
