"""S24/S26: venue net at shutdown is not proof of bot ownership."""
import asyncio
import pytest
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8


def idle(v, ms):
    until = v.t + ms
    while v.t < until:
        v.run_to(v.t + 50)
        v.pump()


@pytest.mark.parametrize('side', ['LONG', 'SHORT'])
def test_shutdown_does_not_send_stop_for_hand_net_while_own_entry_unanswered(tmp_path, monkeypatch, side):
    build = D.H._build
    monkeypatch.setattr(D.H, '_build', lambda *a, **k: build(*a, **{**k, 'mode': 'bar_close'}))
    s,v = R8._make(tmp_path, side, cool=10**7, eo='market')
    s._native_bracket_exits = True
    async def stalled_entry(**k):
        await v.loop.create_future()  # own request has no answer and never lands
    v.new_order = stalled_entry
    s._live_mass_status_reconciler.poll=lambda *a,**k:None
    D.tick(s,v,1000,50000)
    s._bridge._adapter.set('ohlcv_close',50000.)
    s._evaluate(float(D.B+v.t)); v.pump()
    qty = .1 if side == 'LONG' else -.1
    hand = dict(c='web_hand', S='BUY' if qty>0 else 'SELL', k='MARKET', q=.1,
                z=0.,r=False,p=None,f='GTC',oid=next(v.oid),live=True)
    v.o[hand['c']]=hand
    v.otu(hand,'NEW','NEW'); v.fill(hand,.1); idle(v,200)
    assert v.pos == pytest.approx(qty)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(qty)
    assert any(str(p.strategy_id) == 'EXTERNAL' for p in v.cache.positions_open())
    assert not v.reqt
    # An ambiguous lookup must not change who owns this independently
    # identified venue exposure just because the strategy is stopping.
    async def unavailable(*a,**k): raise TimeoutError('venue lookup failed')
    v.query_order=v.query_algo_order=unavailable
    s.stop(); v.pump(); idle(v,2900)
    print('HAND_STOP',side,v.pos,v.reqt,[(str(o.strategy_id),o.status.name) for o in v.cache.orders()])
    assert v.pos == pytest.approx(qty)
    assert not [r for r in v.reqt if r[1] in ('stop','close')]
