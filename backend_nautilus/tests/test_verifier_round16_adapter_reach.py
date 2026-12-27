"""S20/S24: can the real Binance adapter and Nautilus build a mixed group?"""
import pytest
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.execution.messages import GenerateOrderStatusReport
from backend_nautilus.live import episode_ledger as L
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy as Y
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8


def orders_for(rows,cid):
    return [r for r in rows if r.get('cid')==cid]


@pytest.mark.parametrize('direction',['LONG','SHORT'])
@pytest.mark.parametrize('kind',['two_inferred_then_one_real','one_inferred_then_two_real','cancelled_partial'])
def test_lookup_cache_trade_identity(tmp_path,monkeypatch,direction,kind):
    two_real=kind=='one_inferred_then_two_real'
    cancelled=kind=='cancelled_partial'
    dropped=1 if two_real else 2
    plan=[(5+i*100,.03 if two_real or cancelled else .05) for i in range(3 if two_real else (1 if cancelled else 2))]
    s,v=R8._make(tmp_path,direction,cool=10**7,eo='market',entry=plan,lat=20,ack=20)
    reports=[]
    def drop(msg):
        data=msg.get('o',{})
        if msg.get('e')=='ORDER_TRADE_UPDATE' and data.get('x')=='TRADE' and not data.get('R'):
            reports.append(data['t']); return len(reports)<=dropped
        return msg.get('e')=='ORDER_TRADE_UPDATE' and data.get('x') in ('EXPIRED','CANCELED') and not data.get('R')
    v.drop=drop
    D.enter(s,v)
    D.run(s,v,v.t,1080 if two_real else 1260,50000.,10)
    order=next(o for o in v.cache.orders() if not o.is_reduce_only)
    cid=str(order.client_order_id)
    # Route a venue status answer into the same engine used by the adapter's
    # scheduled lookup, while the first slice(s) have no user update.
    async def lookup():
        if cancelled:
            rec=s._live_mass_status_reconciler
            assert await rec._resolve_missing_order(cid,order,v.clock.timestamp_ns()/1e6)
            return
        status=await v.client.generate_order_status_report(GenerateOrderStatusReport(
            instrument_id=v.inst.id,client_order_id=order.client_order_id,
            venue_order_id=None,command_id=UUID4(),ts_init=v.clock.timestamp_ns()))
        assert status is not None
        v.ee.reconcile_execution_report(status)
    task=v.loop.create_task(lookup())
    D.run(s,v,v.t,v.t+40,50000.,5)
    assert task.done() and task.exception() is None, (v.t,task.exception() if task.done() else None)
    if two_real:
        D.run(s,v,v.t,v.t+500,50000.,10)
    raw=orders_for(Y._native_session_booked_fills(s),cid)
    proof=Y._live_order_filled_quantities(s)
    print('LOOKUP',direction,kind,v.t,'venue',v.pos,'cache_proof',proof.get(cid),
          'raw',[(r['trade_id'],r['qty'],r['synthetic']) for r in raw])
    assert proof.get(cid)==pytest.approx(abs(v.pos))
    assert len(raw) >= 1
    if two_real:
        assert len(raw)==3 and sum(L._is_venue_trade_id(r) for r in raw)==2
        assert sum(r["qty"] for r in L.merge_venue_trades(raw,order_filled_qty=proof))==pytest.approx(.09)
        return
    if cancelled:
        assert order.is_closed and len(raw)==1 and L._is_venue_trade_id(raw[0])
        return
    assert any(not L._is_venue_trade_id(r) and r['qty']==pytest.approx(.10) for r in raw), raw
    # Give the ordinary journal one authentic trade while another is still
    # absent in this observation. Do not write a fake OrderFilled or ledger row.
    original_query=v.query_user_trades
    async def one_visible(**kwargs):
        trades=await original_query(**kwargs)
        own=[t for t in trades if t.orderId==v.o[cid]['oid']]
        assert len(own)==2
        return own[:1]
    v.query_user_trades=one_visible
    async def read_one():
        rec=s._live_mass_status_reconciler
        now=v.clock.timestamp_ns()/1e6
        trades=await rec._session_trades_since_anchor(now,{'ms':float(D.B+1000)})
        assert trades is not None and len(trades)==1
    journal_task=v.loop.create_task(read_one())
    D.run(s,v,v.t,v.t+10,50000.,5)
    assert journal_task.done() and journal_task.exception() is None
    capture=[]
    merge=L.merge_venue_trades
    def monitored(own,foreign,**kwargs):
        result=merge(own,foreign,**kwargs)
        capture.extend(orders_for(result,cid))
        return result
    monkeypatch.setattr(L,'merge_venue_trades',monitored)
    info=Y._live_episode_ledger(s)
    print('MIXED',direction,[(r['trade_id'],r['qty'],r['synthetic']) for r in capture],
          info['incomplete_reason'])
    assert sum(r['qty'] for r in capture)==pytest.approx(abs(v.pos))
