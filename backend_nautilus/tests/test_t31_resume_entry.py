"""S25: valid entries are held while transport is lost and resume after recovery."""
import pytest
from backend_nautilus.tests import _t9_live_venue_double as D, test_intrabar_partial_entries as H
from backend_nautilus.tests.test_t31_support import make_t31_session, run_with_watch, watch_poll

@pytest.mark.parametrize('side', ['LONG','SHORT'])
@pytest.mark.parametrize('lane', ['intrabar','bar_close'])
def test_entry_resumes_after_reopen(tmp_path, monkeypatch, lane, side):
    if lane=='bar_close':
        build=H._build
        monkeypatch.setattr(H,'_build',lambda *a,**k:build(*a,**{**k,'mode':lane}))
    s,v,w,f=make_t31_session(tmp_path,side,cool=0,eo='market')
    f.close_stream(); f.allow_connect=lambda:False
    watch_poll(v,w)
    def enter(t):
        if lane=='intrabar': D.enter(s,v,t)
        else:
            D.tick(s,v,t,50000)
            s._bridge._adapter.set('ohlcv_close',50000.)
            s._evaluate(float(D.B+v.t)); v.pump()
    enter(1000)
    run_with_watch(s,v,w,v.t,v.t+250,50000,dt=50)
    assert v.req['entry']==0 and not w.is_alive()
    f.allow_connect=lambda:True
    run_with_watch(s,v,w,v.t,v.t+650,50000,dt=50)
    assert w.is_alive()
    enter(v.t+100)
    run_with_watch(s,v,w,v.t,v.t+400,50000,dt=50)
    assert v.req['entry']>=1 and not v.entry_while_down
