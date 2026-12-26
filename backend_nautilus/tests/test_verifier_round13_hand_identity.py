"""Independent S19/S24 proof with a temporarily unavailable order lookup."""
from __future__ import annotations

import pytest
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8


@pytest.mark.parametrize('direction', ['LONG', 'SHORT'])
@pytest.mark.parametrize('late_report', [False, True])
def test_failed_lookup_does_not_authorize_trading_a_hand_position(tmp_path, direction, late_report):
    s, v = R8._make(tmp_path, direction, cool=10**7)
    m = s._live_mass_status_reconciler
    m._exposure_interval_ms = 5000.0
    D.enter(s, v)
    R8._run(s, v, 2500)
    s._submit_native_exit(D.ExitSignal('max_hold_time', v.px), v.px, D.B + v.t)
    R8._run(s, v, v.t + 3500)
    assert v.pos == 0
    assert s._current_position is None

    side = 'BUY' if direction == 'LONG' else 'SELL'
    expected = .02 if side == 'BUY' else -.02
    o = dict(c='web_r13_hand', S=side, k='MARKET', q=.02, z=0.0, r=False, p=None,
             f='GTC', oid=next(v.oid), live=True)
    v.o[o['c']] = o
    frames = []
    orig_ws = v.ws
    def ws(message, dt=1):
        if message.get('o', {}).get('c') == o['c']:
            frames.append(message)
        else:
            orig_ws(message, dt)
    v.ws = ws
    calls = []
    orig_query = v.query_order
    async def query(*args, **kwargs):
        oid = kwargs.get('order_id')
        if oid is None or str(oid) != str(o['oid']):
            return await orig_query(*args, **kwargs)
        calls.append(v.t)
        if late_report and frames:
            for msg in frames:
                orig_ws(msg)
            frames.clear()
        await v.call('hand_order_lookup', o['c'], lambda: None)
        raise D.err(-1008, 'order endpoint temporarily unavailable')
    v.query_order = query
    v.otu(o, 'NEW', 'NEW')
    v.fill(o, .02)
    baseline = len(v.reqt)
    equity = s._native_current_equity
    m.request_read()
    R8._run(s, v, v.t + 65_000)
    requests = [kind for _, kind, _ in v.reqt[baseline:]
                if kind in ('entry', 'close', 'stop', 'target', 'modify', 'cancel', 'cancel_stop')]
    actual = float(v.pf.net_position(v.inst.id))
    synthetic = [str(x.client_order_id) for x in v.cache.orders()
                 if str(x.client_order_id).startswith('RTB-RECON-POS')]
    print('hand-identity', direction, late_report, 'venue/cache', v.pos, actual,
          'mutations', requests, 'synthetic', synthetic, 'lookup_attempts', len(calls), flush=True)
    # With a lost report it is legitimate for local inventory to remain flat:
    # it is not legitimate to invent a bot fill or send orders about it.
    assert v.pos == pytest.approx(expected)
    assert not requests
    assert not synthetic
    assert s._native_current_equity == pytest.approx(equity)
    if late_report:
        assert actual == pytest.approx(expected)
