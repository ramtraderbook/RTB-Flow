"""S24/S26: the shutdown says the truth about entries and about the stop."""
from types import SimpleNamespace
import pytest
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8
from nautilus_trader.model.identifiers import ClientOrderId
from backend_nautilus.signals.models import ExecutionConfig
import scripts.run_live_nautilus as runner


def idle(v, ms):
    until = v.t + ms
    while v.t < until:
        v.run_to(v.t + 50)
        v.pump()


@pytest.mark.parametrize('side', ['LONG', 'SHORT'])
@pytest.mark.parametrize('case', ['live', 'filled', 'partial', 'refused', 'never', 'lookup_fail'])
@pytest.mark.parametrize('lane', ['intrabar', 'bar_close'])
def test_entry_shutdown_matrix(tmp_path, monkeypatch, lane, case, side):
    if lane == 'bar_close':
        build = D.H._build
        monkeypatch.setattr(D.H, '_build', lambda *a, **k: build(*a, **{**k, 'mode': lane}))
    plan={'live':[(99999,.1)], 'partial':[(5,.04)]}.get(case,[(5,.1)])
    s,v=R8._make(tmp_path,side,cool=10**7,eo='market' if lane=='bar_close' else 'limit_ioc',entry=plan)
    if lane=='bar_close' and case=='live':
        for spec in s._strategies.values(): spec.execution=ExecutionConfig(entry_order='limit',entry_offset_bps=1,entry_timeout_seconds=600)
    if lane == 'bar_close':
        s._native_bracket_exits = False
    # A session measures its clock on connect; unmeasured, the wait outlasts the bound.
    v.client._rtb_clock_offset_ms = 0.0
    rec=s._live_mass_status_reconciler
    saved_poll=rec.poll; rec.poll=lambda *a,**k:None
    if case=='refused': v.fail['entry']=D.err(-2019,'Margin is insufficient.')
    if case=='never':
        async def submit(**kwargs): raise D.err(-1007,'No known outcome')
        v.new_order=submit
    if case=='lookup_fail':
        async def unavailable(*a,**k): raise TimeoutError('venue lookup failed')
        v.query_order=v.query_algo_order=v.query_futures_position_risk=unavailable
    v.drop=lambda evt:True
    if lane=='intrabar': D.enter(s,v)
    else:
        D.tick(s,v,1000,50000); s._bridge._adapter.set('ohlcv_close',50000.0); s._evaluate(float(D.B+v.t)); v.pump()
    idle(v,45); rec.poll=saved_poll
    pre=v.pos
    s.stop(); v.pump(); idle(v,10500)
    why=runner._wait_for_shutdown_close_booking(s, wait_s=0)
    cash=sum((1 if o['S']=='SELL' else -1)*q*px-q*px*.0005 for _,_,o,q,px in v.trades)
    booked=sum(float(r.get('realized_pnl') or 0) for r in s.native_trade_history)
    print('MATRIX',lane,case,side,'pre',pre,'pos',v.pos,'stops',v.stops(),'live',[(o['k'],o['r'],o['q']) for o in v.o.values() if o['live']], 'why',why, 'cash',cash,'booked',booked, 'orders',[(o.status.name,str(o.client_order_id)) for o in v.cache.orders()])
    if case=='lookup_fail':
        assert why is not None
        assert not s.native_trade_history or all(r['status']!='CLOSED' for r in s.native_trade_history)
    else:
        assert not why and v.pos==0 and not [o for o in v.o.values() if o['live']]
        assert booked==pytest.approx(cash,abs=.02)


@pytest.mark.parametrize('side', ['LONG', 'SHORT'])
def test_shutdown_must_not_claim_last_stop_read_while_rest_is_now_unavailable(tmp_path, side, caplog):
    s,v=R8._make(tmp_path,side,cool=10**7,entry=[(5,.1)])
    D.enter(s,v); D.run(s,v,v.t,1600,50000,20)
    assert v.pos and v.stops() >= abs(v.pos)
    v.fail['close']=D.err(-1008,'busy')
    s.stop(); idle(v,1000)
    # A subsequent loss of protection and loss of visibility cannot inherit a
    # previous affirmative proof. It must say unverified, not "kept".
    for o in v.o.values():
        if o.get('algo'): o['live']=False
    v.fail['stop']=D.err(-1008,'busy')
    async def unreachable(*a,**k): raise TimeoutError('positionRisk unavailable')
    v.query_futures_position_risk=unreachable
    idle(v,9200)
    assert abs(v.pos)>0 and v.stops()==0
    why=runner._wait_for_shutdown_close_booking(s,wait_s=0)
    print('STOP_TRUTH',side,why,s._shutdown_truth_summary())
    assert 'protective_stop_kept=unverified' in why
    assert 'protective stop kept at venue' not in caplog.text
    assert s._shutdown_truth_summary()['protective_stop_kept'] is not True


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_unresolved_entry_at_the_bound_is_named(tmp_path, side):
    s, v = R8._make(tmp_path, side, cool=10**7, eo="limit_ioc", entry=[(5, .1)])
    async def submit(**kwargs):
        raise D.err(-1007, "No known outcome")
    v.new_order = submit
    D.enter(s, v)
    idle(v, 45)
    s.stop(); v.pump(); idle(v, 10500)
    why = runner._wait_for_shutdown_close_booking(s, wait_s=0)
    assert "entry_outcome_unresolved=true" in why
    assert v.pos == 0


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("stop_at", range(5_550, 5_800, 50))
def test_ctrl_c_while_the_owner_is_unresolved_leaves_the_fill_covered(tmp_path, side, stop_at):
    from backend_nautilus.tests.test_t31_support import make_t31_session, watch_poll

    s, v, watcher, fake = make_t31_session(
        tmp_path, side, cool=10**7, eo="limit_ioc", entry=[(5, .1)],
    )
    original = v.call

    async def call(role, cid, perform):
        if role != "entry":
            return await original(role, cid, perform)

        def late():
            perform()
            v.pump()

        v.at(4_300, late)

        def unknown():
            raise D.err(-1007, "unknown")

        return await original(role, cid, unknown)

    v.call = call

    def run(until):
        while v.t < until:
            D.tick(s, v, v.t + 50, 50_000.0)
            watch_poll(v, watcher)
            if v.t >= 1_100 and not v.drop:
                fake.allow_connect = lambda: False
                fake.close_stream(reason="cut")
                v.drop = lambda message: True

    D.enter(s, v)
    run(stop_at)
    s.stop()
    v.pump()
    idle(v, 11_000)
    why = runner._wait_for_shutdown_close_booking(s, wait_s=0)
    assert v.stops() + 1e-9 >= abs(v.pos) or (why and v.stops() > 0), (v.pos, why, v.reqt)
