"""Independent T25 probes, S6/S19/S24; venue state is the oracle."""
from collections import Counter, deque

import pytest
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8


def stops(v):
    return [o for o in v.o.values() if o.get('algo') and o['live'] and not o.get('oid')]


def external(v, cid, qty, *, reduce=False):
    o = dict(c=cid, S='BUY' if (v.sign > 0) != reduce else 'SELL', k='MARKET',
             q=qty, z=0., r=reduce, p=None, f='GTC', oid=next(v.oid), live=True)
    v.o[cid] = o
    v.otu(o, 'NEW', 'NEW')
    v.fill(o, qty)
    return o


WEIGHTS = dict(query_futures_position_risk=5, query_open_algo_orders=1,
               query_open_orders=1, query_user_trades=5, query_order=1,
               query_algo_order=1, query_all_orders=5, query_all_algo_orders=5)


def setup_case(tmp, direction, path, *, foreign=False, refuse=False):
    plan = [(3000000, .1)] if path == 'working' else [(15, 0. if foreign else .04)]
    s, v = R8._make(tmp, direction, cool=10**7, entry=plan)
    m = s._live_mass_status_reconciler
    m._exposure_interval_ms = 5000.
    ctl = dict(down=True, release_stream=False, refuse=refuse)
    queries = []
    for key in WEIGHTS:
        f = getattr(v, key)
        async def counted(*a, key=key, f=f, **k):
            queries.append((v.t, key, WEIGHTS[key]))
            if ctl['down'] and key in ('query_order', 'query_all_orders'):
                raise D.err(-1008, 'injected unavailable identity')
            return await f(*a, **k)
        setattr(v, key, counted)
    v.drop = lambda msg: not ctl['release_stream'] and msg.get('e') == 'ORDER_TRADE_UPDATE' and (
        str(msg.get('o', {}).get('c', '')).startswith('web_') or
        (path == 'missing' and not msg.get('o', {}).get('R')))
    if refuse:
        v.fail['stop'] = lambda _cid: D.err(-1008, 'injected stop refusal') if ctl['refuse'] else None
    D.enter(s, v)
    R8._run(s, v, 1500)
    if path == 'working' or foreign:
        external(v, 'web_first', .04)
    m.request_read()
    return s, v, m, ctl, queries


def step(s, v, ms, price=50000., audit=None):
    D.run(s, v, v.t, v.t + ms, price, 50, audit)


def identities(v):
    return [(x['c'], x['S'], x['q'] - x['z']) for x in stops(v)]


def assert_single(v, qty):
    assert len(stops(v)) == 1, (v.t, v.pos, identities(v), v.reqt[-25:])
    o = stops(v)[0]
    assert o['r'] and o['S'] == ('SELL' if v.sign > 0 else 'BUY')
    assert o['q'] - o['z'] >= qty - 1e-9, (v.t, v.pos, identities(v))


@pytest.mark.parametrize('direction', ['LONG', 'SHORT'])
@pytest.mark.parametrize('path', ['missing', 'working'])
def test_provisional_trigger_resolves_after_lookup_recovers(tmp_path, direction, path):
    s, v, m, ctl, _queries = setup_case(tmp_path, direction, path)
    step(s, v, 28000)
    assert_single(v, .04)
    stop = stops(v)[0]
    step(s, v, 6000, stop['sp'] - v.sign * 2.)
    assert not v.pos and not stops(v) and not v.req['close']
    assert m.entry_hold_reason()
    ctl['down'] = False
    ctl['release_stream'] = True
    if path == 'working':
        own = next(o for o in v.o.values() if not o['r'] and not o['c'].startswith('web_'))
        assert own['z'] == 0
        v.end(own, 'EXPIRED')
    step(s, v, 110000, 50000. if path == 'working' else stop['sp'] - v.sign * 2.)
    closed = [x for x in s.native_trade_history if x.get('status') == 'CLOSED']
    expected_cash = sum((1 if o['S'] == 'SELL' else -1) * q * px - q * px * .0005
                        for _, _, o, q, px in v.trades)
    print('TRIGGER_RESOLVE', path, direction, m.entry_hold_reason(),
          len(closed), s._native_current_equity, expected_cash, v.t)
    assert not v.pos and not stops(v) and not v.req['close']
    print('IDENTITY_STATE', m._ambiguous_entry_cid, m.status(), [(str(o.client_order_id), str(o.status), float(o.filled_qty)) for o in v.cache.orders()])
    assert not m.entry_hold_reason()
    if path == 'missing':
        assert len(closed) == 1
        assert closed[0]['realized_pnl'] == pytest.approx(expected_cash, abs=.01)
    else:
        assert not closed
