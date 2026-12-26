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
def test_provisional_resize_retires_original(tmp_path, direction, path):
    s, v, _m, ctl, _queries = setup_case(tmp_path, direction, path, foreign=True)
    step(s, v, 28000)
    assert_single(v, .04)
    old = stops(v)[0]['c']
    transitions = []
    algo = v.algo
    def observe(o, status, *a, **k):
        transitions.append((v.t, status, o['c'], len(stops(v))))
        return algo(o, status, *a, **k)
    v.algo = observe
    external(v, 'web_growth', .03)
    step(s, v, 40000)
    resting = [(o['c'], o['q']) for o in stops(v)]
    ctl['down'] = False
    step(s, v, 62000)
    print('RESIZE', direction, path, 'transitions', transitions, 'before authority', resting, 'after authority', [(o['c'], o['q']) for o in stops(v)])
    assert len(resting) == 1 and resting[0][0] != old and resting[0][1] == pytest.approx(.07), resting
    assert abs(v.pos) == pytest.approx(.07) and not stops(v) and not v.req['close']
