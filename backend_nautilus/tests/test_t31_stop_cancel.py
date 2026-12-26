"""S26: a flat venue does not confirm orders left behind by a shutdown."""
import pytest
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8
import scripts.run_live_nautilus as runner


@pytest.mark.parametrize('side', ['LONG','SHORT'])
def test_shutdown_does_not_finish_before_own_stop_cancel_is_known(tmp_path, side):
    s,v = R8._make(tmp_path,side,cool=10**7,entry=[(5,.1)])
    D.enter(s,v); D.run(s,v,v.t,4500,50000,20)
    assert v.pos and v.stops()>=abs(v.pos)
    failures=[]
    def once(cid):
        if failures: return None
        failures.append(cid); return D.err(-1008,'busy')
    v.fail['cancel_stop']=once
    s.stop(); v.pump()
    end=v.t+10300
    while v.t<end:
        v.run_to(v.t+50); v.pump()
    reason=runner._wait_for_shutdown_close_booking(s,wait_s=0)
    print('CANCEL_END',side,reason,'net',v.pos,'stop',v.stops(),'req',v.reqt,'failures',failures)
    assert v.pos==0 and failures
    assert v.stops()==0 or reason, 'live own stop left behind with no incomplete marker'
