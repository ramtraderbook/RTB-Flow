"""S20/S24: cumulative status and partial trade-journal visibility at flat."""
import pytest
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.execution.messages import GenerateOrderStatusReport
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy as Y
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8


@pytest.mark.parametrize('direction',['LONG','SHORT'])
@pytest.mark.parametrize('journal_before_snapshot',[False,True])
def test_flat_after_two_aggregate_lookups_and_partial_journal(tmp_path,direction,journal_before_snapshot):
    s,v=R8._make(tmp_path,direction,cool=10**7,eo='market',entry=[(5,.05),(105,.05)],lat=20,ack=20)
    gate=ExecutionGate(enabled=True,dry_run=False,max_position_usdt=100000.,
                       max_daily_loss_usdt=4.,session_start_equity=100000.)
    s._config.execution_gate=gate
    v.close_plan=[(5,.05),(105,.05)]
    v.drop=lambda m:m.get('e')=='ORDER_TRADE_UPDATE' and m.get('o',{}).get('x')=='TRADE'
    D.enter(s,v)
    D.run(s,v,v.t,1260,50000.,10)
    async def lookup(order):
        report=await v.client.generate_order_status_report(GenerateOrderStatusReport(
            instrument_id=v.inst.id,client_order_id=order.client_order_id,
            venue_order_id=None,command_id=UUID4(),ts_init=v.clock.timestamp_ns()))
        assert report is not None
        assert v.ee.reconcile_execution_report(report)
    def apply(order):
        task=v.loop.create_task(lookup(order)); D.run(s,v,v.t,v.t+40,50000.,5)
        assert task.done() and task.exception() is None
    opening=next(o for o in v.cache.orders() if not o.is_reduce_only)
    apply(opening)
    from backend_nautilus.signals import yaml_signal_strategy as y
    D.run(s,v,v.t,v.t+250,50000.,10)
    assert s._submit_native_exit(y.ExitSignal('max_hold_time',50000.),50000.,D.B+v.t)
    D.run(s,v,v.t,v.t+250,50000.,10)
    assert v.pos==0 and len(v.trades)==4
    closing=next(o for o in v.cache.orders() if o.order_type.name=='MARKET' and o.is_reduce_only)
    if not journal_before_snapshot:
        apply(closing)
    ids={int(str(opening.venue_order_id)),int(str(closing.venue_order_id))}
    request=v.query_user_trades
    async def one_per_order(**kwargs):
        found={}
        for fill in await request(**kwargs):
            if fill.orderId in ids:
                found.setdefault(fill.orderId,fill)
        return list(found.values())
    v.query_user_trades=one_per_order
    rec=s._live_mass_status_reconciler
    task=v.loop.create_task(rec._session_trades_since_anchor(v.clock.timestamp_ns()/1e6,{'ms':float(D.B+1000)}))
    D.run(s,v,v.t,v.t+20,50000.,5)
    assert task.done() and task.exception() is None and len(task.result())==2
    if journal_before_snapshot:
        apply(closing)
    truth=-v.fees
    before=sum(r['realized_pnl'] for r in s.native_trade_history)
    if hasattr(Y,'_reconcile_native_ledger_on_close'):
        Y._reconcile_native_ledger_on_close(s,{'ts_event':v.clock.timestamp_ns()},force=True)
    rows=[r for r in s.native_trade_history if r.get('status')=='CLOSED']
    cash=sum(r['realized_pnl'] for r in rows)
    eq=s._native_current_equity-100000.
    why=getattr(s,'_native_result_incomplete_reason',None)
    print('FLAT_MIXED',direction,'venue',truth,'before',before,'after',cash,'equity_delta',eq,'incomplete',why,'tripped',gate._tripped,'journal_before_snapshot',journal_before_snapshot)
    assert gate._tripped
    if why:
        assert eq <= truth+1e-8
    else:
        assert cash==pytest.approx(truth,rel=0,abs=1e-8)
        assert eq==pytest.approx(truth,rel=0,abs=1e-8)
    if hasattr(Y,'_reconcile_native_ledger_on_close'):
        v.query_user_trades=request
        task=v.loop.create_task(rec._session_trades_since_anchor(v.clock.timestamp_ns()/1e6,{'ms':float(D.B+1000)}))
        D.run(s,v,v.t,v.t+20,50000.,5)
        assert task.done() and task.exception() is None and len(task.result())==4
        Y._reconcile_native_ledger_on_close(s,{'ts_event':v.clock.timestamp_ns()},force=True)
        assert not s._native_result_incomplete_reason
        assert sum(r['realized_pnl'] for r in s.native_trade_history)==pytest.approx(truth,rel=0,abs=1e-8)
        assert s._native_current_equity-100000.==pytest.approx(truth,rel=0,abs=1e-8)
        assert gate._tripped
