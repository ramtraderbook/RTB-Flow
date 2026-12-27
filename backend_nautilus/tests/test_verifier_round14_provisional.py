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
@pytest.mark.parametrize('action', ['trigger', 'refuse', 'cross', 'growth', 'different_qty', 'foreign', 'cancel_report', 'outage'])
def test_provisional_lifecycle(tmp_path, direction, path, action):
    s, v, m, ctl, queries = setup_case(tmp_path, direction, path,
        foreign=action in ('foreign', 'cancel_report'), refuse=action == 'refuse')
    fired = []
    max_double = []
    flat_samples = []
    def monitor(_t):
        if len(stops(v)) > 1:
            max_double.append((v.t, v.pos, identities(v)))
        if abs(v.pos) < 1e-9 and stops(v):
            flat_samples.append((v.t, identities(v)))
    if action == 'cross':
        step(s, v, 22000, 50000. - v.sign * 400., monitor)
        assert not stops(v) and not v.req['close']
        assert m.entry_hold_reason()
    elif action == 'refuse':
        step(s, v, 22000, audit=monitor)
        assert not stops(v) and v.req['stop'] and not v.req['close']
        ctl['refuse'] = False
    step(s, v, 28000, audit=monitor)
    assert abs(v.pos) == pytest.approx(.04)
    assert_single(v, .04)
    assert m.entry_hold_reason() == "mass_status_order_identity_unproved" and not v.req['close']
    assert abs(float(v.pf.net_position(v.inst.id))) < 1e-9
    prov = stops(v)[0]
    if action == 'trigger':
        step(s, v, 6000, prov['sp'] - v.sign * 2., monitor)
        assert not v.pos and not stops(v) and not v.req['close']
        assert not [r for r in s.native_trade_history if r.get('status') == 'CLOSED']
        assert m.entry_hold_reason()
    elif action == 'growth':
        external(v, 'web_increase', .03)
        step(s, v, 40000, audit=monitor)
        assert abs(v.pos) == pytest.approx(.07)
        assert_single(v, .07)
        assert not v.req['close']
        assert not max_double, max_double[:3]
    elif action == 'different_qty':
        if path == 'working':
            own = next(o for o in v.o.values() if not o['r'] and not o['c'].startswith('web_'))
            v.fill(own, .03)
            v.end(own, 'EXPIRED')
        else:
            external(v, 'web_reduce', .01, reduce=True)
        ctl['down'] = False
        step(s, v, 50000, audit=monitor)
        print('QUANTITY', path, direction, v.pos, v.stops(), m.entry_hold_reason(), identities(v))
        assert abs(v.pos) == pytest.approx(.07 if path == 'working' else .03)
        assert_single(v, abs(v.pos))
        assert not v.req['close']
    elif action in ('foreign', 'cancel_report'):
        cancel = v.cancel_algo_order
        async def race(*a, **k):
            if action == 'cancel_report' and not fired:
                fired.append(v.t)
                ctl['release_stream'] = True
                external(v, 'web_during_cancel', .01)
            return await cancel(*a, **k)
        v.cancel_algo_order = race
        ctl['down'] = False
        step(s, v, 62000, audit=monitor)
        assert abs(v.pos) == pytest.approx(.05 if action == 'cancel_report' else .04)
        assert not stops(v) and not v.req['close']
        assert (bool(fired) == (action == 'cancel_report'))
    elif action == 'outage':
        step(s, v, 600000, audit=monitor)
        assert m.entry_hold_reason() == "mass_status_order_identity_unproved" and not v.req['close']
        assert_single(v, .04)
        combined = sorted(queries + [(t, 'write:' + k, 1) for t, k, _ in v.reqt])
        q = deque(); best = total = 0
        for record in combined:
            t, _k, w = record
            while q and q[0][0] <= t - 60000:
                total -= q.popleft()[2]
            q.append(record)
            total += w
            best = max(best, total)
        by_key = Counter(k for _, k, _ in combined)
        print('BUDGET', direction, path, best, len(combined), dict(by_key), v.t)
        assert best < 2400 and by_key['query_order'] > 0
    assert not flat_samples, flat_samples[:3]
    if action != 'different_qty':  # accepted replacement may overlap during this confirmed handoff
        assert not max_double, max_double[:3]
    assert not v.exc and not D.EXQ, (v.exc, D.EXQ)


@pytest.mark.parametrize('direction', ['LONG', 'SHORT'])
@pytest.mark.parametrize('mode', ['not_received', 'refused'])
def test_inflight_entry_releases_on_authoritative_absence(tmp_path, direction, mode):
    s, v = R8._make(tmp_path, direction, cool=10**7)
    orig = v.new_order
    lost = []
    async def transport(**kw):
        if kw.get('reduce_only') == 'True':
            return await orig(**kw)
        lost.append(v.t)
        if mode == 'refused':
            raise D.err(-2010, 'venue refused new order')
        # Simulate ACK timeout without publishing a synthetic adapter result:
        # the engine has already marked the genuine submission in flight.
        await v.loop.create_future()
    v.new_order = transport
    D.enter(s, v)
    step(s, v, 1600)
    assert lost
    order = next(o for o in v.cache.orders() if not o.is_reduce_only)
    # The policy uses the engine's own scheduled reconciliation method.
    for _ in range(20):
        step(s, v, 4000)
        if order.is_closed:
            break
        task = v.loop.create_task(v.ee._check_inflight_orders())
        step(s, v, 500)
        assert task.done() and task.exception() is None
    terminal_at = v.t
    step(s, v, 50000 if mode == "not_received" else 2000)
    m = s._live_mass_status_reconciler
    print('INFLIGHT', mode, direction, v.t, str(order.status), m.entry_hold_reason())
    assert order.is_closed and terminal_at <= 100000
    assert not m.entry_hold_reason() and not v.pos and not stops(v)
