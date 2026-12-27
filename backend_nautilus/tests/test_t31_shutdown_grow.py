"""S6/S26: a second entry slice grows exposure after the strategy has stopped."""
import pytest
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8
import scripts.run_live_nautilus as runner


@pytest.mark.parametrize('side', ['LONG','SHORT'])
@pytest.mark.parametrize('lane', ['intrabar','bar_close'])
def test_shutdown_stop_covers_late_remainder_if_close_refused(tmp_path, monkeypatch, lane, side):
    if lane=='bar_close':
        build=D.H._build
        monkeypatch.setattr(D.H,'_build',lambda *a,**k:build(*a,**{**k,'mode':lane}))
    s,v=R8._make(tmp_path,side,cool=10**7,eo='market' if lane=='bar_close' else 'limit_ioc',entry=[(5,.04),(2200,.06)])
    rec=s._live_mass_status_reconciler
    saved=rec.poll; rec.poll=lambda *a,**k:None
    v.drop=lambda evt: evt.get('e')=='ORDER_TRADE_UPDATE'
    v.fail['close']=D.err(-1008,'busy')
    v.fail['cancel']=D.err(-1008,'busy')
    if lane=='intrabar': D.enter(s,v)
    else:
        D.tick(s,v,1000,50000);s._bridge._adapter.set('ohlcv_close',50000.0);s._evaluate(float(D.B+v.t));v.pump()
    v.run_to(v.t+45);v.pump()
    assert abs(v.pos)==pytest.approx(.04)
    rec.poll=saved
    s.stop();v.pump()
    end=v.t+10300
    while v.t<end:
        v.run_to(v.t+50); v.pump()
    reason=runner._wait_for_shutdown_close_booking(s,wait_s=0)
    print('SHUT_GROW',lane,side,'truth',s._shutdown_truth_summary(),'venue',v.pos,'stop',v.stops(),'req',v.reqt,'reason',reason)
    assert abs(v.pos)==pytest.approx(.1) and reason
    assert v.stops()>=abs(v.pos)
