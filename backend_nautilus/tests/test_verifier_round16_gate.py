"""S24: a real gate on both sides, with the venue double as the cash oracle."""
import pytest
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.signals import yaml_signal_strategy as y
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8


def setup(tmp_path, direction):
    tmp_path.mkdir(parents=True,exist_ok=True)
    s,v = R8._make(tmp_path, direction, cool=10**7, eo='market', entry=[(5,.1)], lat=20, ack=20)
    D.tick(s,v,1000,50000.)
    D.tick(s,v,1010,50000.)
    s._last_signal_time.clear()
    s._bridge._adapter.set('ohlcv_close',50001.)
    R8._run(s,v,3000,50000.)
    assert abs(v.pos) == pytest.approx(.1)
    return s,v


def venue_cash(v):
    return sum((1 if o['S']=='SELL' else -1)*q*px - q*px*.0005 for _,_,o,q,px in v.trades)


@pytest.mark.parametrize('direction',['LONG','SHORT'])
@pytest.mark.parametrize('breach',[False,True])
def test_real_close_gate_with_limit_around_venue_cash(tmp_path, direction, breach):
    # First obtain the expected loss through exchange fills alone. Recreate
    # the same venue schedule, now with the gate just above or below it.
    s0,v0=setup(tmp_path/'oracle',direction)
    px=50000.-v0.sign*300
    v0.price(px); R8._run(s0,v0,4500,px)
    assert v0.pos == 0
    cash=venue_cash(v0)
    s,v=setup(tmp_path/'probe',direction)
    gate=ExecutionGate(enabled=True,dry_run=False,max_position_usdt=100000.,
                       max_daily_loss_usdt=-cash+(-.001 if breach else .001),
                       session_start_equity=100000.)
    s._config.execution_gate=gate
    seen=[]
    check=gate.check_daily_loss_and_maybe_trip
    def observe(eq):
        row=s.native_trade_history[-1]
        seen.append((eq,row['realized_pnl'],row['exit_fill_quantity']))
        return check(eq)
    gate.check_daily_loss_and_maybe_trip=observe
    v.price(px); R8._run(s,v,4500,px)
    assert v.pos == 0 and venue_cash(v) == pytest.approx(cash)
    assert seen and seen[0] == pytest.approx((100000.+cash,cash,.1),abs=1e-6)
    assert gate._tripped is breach
    assert gate.allow_exit(symbol='BTCUSDT')


@pytest.mark.parametrize('direction',['LONG','SHORT'])
@pytest.mark.parametrize("delta",[.00005,.0005,.02])
@pytest.mark.parametrize("incomplete",[False,True])
def test_late_fee_crosses_real_gate(tmp_path, monkeypatch, direction, delta, incomplete):
    s,v=setup(tmp_path,direction)
    px=50000.-v.sign*300
    v.price(px); R8._run(s,v,4500,px)
    assert v.pos==0
    old=s._native_current_equity
    gate=ExecutionGate(enabled=True,dry_run=False,max_position_usdt=100000.,
                       max_daily_loss_usdt=100000.-old+delta/2,session_start_equity=100000.)
    s._config.execution_gate=gate
    assert not gate.check_daily_loss_and_maybe_trip(old)
    real=y.YAMLSignalStrategy._live_episode_ledger
    def later(self):
        info=real(self)
        assert not info['incomplete_reason']
        ep=info['episodes'][-1]
        # Authoritative venue commission is slightly greater than initially booked.
        ep['result']-=delta
        info['result_total']-=delta
        if incomplete:
            info['incomplete_reason']='commission_conversion_pending'
            ep['incomplete']=True
        return info
    monkeypatch.setattr(y.YAMLSignalStrategy,'_live_episode_ledger',later)
    y.YAMLSignalStrategy._reconcile_native_ledger_on_close(s,{'ts_event':0},force=True)
    print('late fee',old,s._native_current_equity,s.native_trade_history[-1]['realized_pnl'],gate._tripped)
    assert gate._tripped
    assert s._native_current_equity == pytest.approx(old-delta,abs=1e-8,rel=0)
    assert gate.allow_exit(symbol='BTCUSDT')


@pytest.mark.parametrize('direction',['LONG','SHORT'])
@pytest.mark.parametrize('finish',['stop','market'])
def test_a_tripped_gate_allows_protection_and_market_exit(tmp_path,direction,finish):
    s,v=setup(tmp_path,direction)
    gate=ExecutionGate(enabled=True,dry_run=False,max_position_usdt=100000.,
                       max_daily_loss_usdt=35.,session_start_equity=100000.)
    s._config.execution_gate=gate
    assert gate.check_daily_loss_and_maybe_trip(99964.99)
    assert gate._tripped and not gate.enabled
    old=next(r for r in v.o.values() if r.get('algo') and r['live'])
    task=v.loop.create_task(v.cancel_algo_order(client_algo_id=old['c']))
    D.run(s,v,v.t,v.t+2500,50000.,20)
    assert task.done() and task.exception() is None
    renewed=[r for r in v.o.values() if r.get('algo') and r['live'] and not r.get('oid')]
    assert len(renewed)==1 and renewed[0]['c']!=old['c'] and v.stops()>=abs(v.pos)
    if finish=='market':
        s._submit_native_exit(y.ExitSignal('max_hold_time',50000.),50000.,D.B+v.t)
        D.run(s,v,v.t,v.t+2500,50000.,20)
        assert v.req['close']
    else:
        px=renewed[0]['sp']-v.sign*2
        D.run(s,v,v.t,v.t+2500,px,20)
    assert v.pos==0 and v.stops()==0 and gate._tripped


@pytest.mark.parametrize('direction',['LONG','SHORT'])
@pytest.mark.parametrize('wrong_cumulative_delta',[-10.,10.])
def test_first_gate_observation_uses_venue_rows_not_unreconciled_cumulative(tmp_path,monkeypatch,direction,wrong_cumulative_delta):
    s,v=setup(tmp_path,direction)
    px=50000.-v.sign*300
    expected=(-.1*300 - .1*.0005*(50000.+px))
    # Put the two inputs on opposite sides of the limit in both directions.
    max_loss=-expected + (-1. if wrong_cumulative_delta>0 else 1.)
    gate=ExecutionGate(enabled=True,dry_run=False,max_position_usdt=100000.,
                       max_daily_loss_usdt=max_loss,session_start_equity=100000.)
    s._config.execution_gate=gate
    accrued=[]
    raw=y.YAMLSignalStrategy._record_native_equity_snapshot
    def stale_cumulative(self,position,**kwargs):
        if self is s:
            closed=[r for r in s.native_trade_history if r.get('status')=='CLOSED']
            accrued.append(closed[-1]['realized_pnl'])
            position=dict(position,realized_pnl=float(position['realized_pnl'])+wrong_cumulative_delta)
        return raw(self,position,**kwargs)
    monkeypatch.setattr(y.YAMLSignalStrategy,'_record_native_equity_snapshot',stale_cumulative)
    v.price(px); R8._run(s,v,4500,px)
    assert v.pos==0 and venue_cash(v)==pytest.approx(expected)
    assert accrued==pytest.approx([expected])
    assert s._native_current_equity==pytest.approx(100000.+expected,rel=0,abs=1e-8)
    assert gate._tripped is (wrong_cumulative_delta>0)
