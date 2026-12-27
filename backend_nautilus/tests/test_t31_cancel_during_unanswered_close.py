"""S6: do not cancel the sole working stop merely because a close was sent."""
import pytest
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8

@pytest.mark.parametrize('side',['LONG','SHORT'])
def test_unanswered_close_cannot_replace_the_only_stop(tmp_path,side):
    s,v=R8._make(tmp_path,side,cool=10**7,eo='limit_fok',entry=[(2,.014),(7,.025),(8,.061)],lat=267,ack=267)
    v.client._rtb_clock_offset_ms=0.
    def idle(end,check=lambda:None):
        while v.t<end:
            v.run_to(min(end,v.t+25)); v.pump()
            for _ in range(2): s._live_status_poll_now(); v.pump()
            check()
    D.tick(s,v,1000,50000.); idle(31000)
    D.enter(s,v,31025); idle(33000)
    assert abs(v.pos)==pytest.approx(.1) and v.stops()>=abs(v.pos)
    assert len([1 for _,kind,_ in v.reqt if kind=='stop'])==1
    sent=[]
    def fail_first(cid):
        sent.append(cid)
        return D.err(-1007,'unknown') if len(sent)==1 else None
    v.fail['close']=fail_first
    s._submit_native_exit(D.ExitSignal('max_hold_time',v.px),v.px,D.B+v.t); v.pump()
    naked=[]
    idle(40000,lambda:naked.append(v.t) if abs(v.pos)>1e-9 and v.stops()+v.closes()+1e-9<abs(v.pos) else None)
    print('CLOSE_PROBE',side,'naked_ms',25*len(naked),'flat',not v.pos,'live_stop_qty',v.stops(),'req',v.reqt,flush=True)
    assert len(sent)==2 and not v.pos and v.stops()==0 and not v.exc
    assert not naked
    v.loop.close()


@pytest.mark.parametrize('side',['LONG','SHORT'])
def test_answered_close_still_releases_the_stop_once_flat(tmp_path,side):
    s,v=R8._make(tmp_path,side,cool=10**7,eo='limit_fok',entry=[(2,.014),(7,.025),(8,.061)],lat=267,ack=267)
    v.client._rtb_clock_offset_ms=0.
    def idle(end,check=lambda:None):
        while v.t<end:
            v.run_to(min(end,v.t+25)); v.pump()
            for _ in range(2): s._live_status_poll_now(); v.pump()
            check()
    D.tick(s,v,1000,50000.); idle(31000)
    D.enter(s,v,31025); idle(33000)
    s._submit_native_exit(D.ExitSignal('max_hold_time',v.px),v.px,D.B+v.t); v.pump()
    naked=[]
    idle(40000,lambda:naked.append(v.t) if abs(v.pos)>1e-9 and v.stops()+1e-9<abs(v.pos) else None)
    assert not v.pos and v.stops()==0 and v.closes()==0 and not v.exc
    assert len([1 for _,kind,_ in v.reqt if kind=='close'])==1
    assert not naked
    v.loop.close()
