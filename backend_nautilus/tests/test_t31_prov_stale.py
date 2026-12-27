"""T28/S6: delayed flat positionRisk must not strip an accepted provisional stop."""
import msgspec
import pytest
from backend_nautilus.tests import _t9_live_venue_double as D, test_t25_provisional_lifecycle as T25

@pytest.mark.parametrize('side', ['LONG','SHORT'])
def test_single_stale_flat_does_not_cancel_only_accepted_provisional_stop(tmp_path, side):
    s,v,m,_,_=T25._ambiguous(tmp_path,'missing',side)
    assert abs(v.pos)==pytest.approx(.1) and v.stops()>=abs(v.pos)
    assert float(v.pf.net_position(v.inst.id))==0
    before={o['c'] for o in T25._live_stops(v)}
    orig=v.query_futures_position_risk; served=[]
    async def once(*a,**k):
        rows=await orig(*a,**k)
        if not served:
            served.append(v.t)
            return [msgspec.structs.replace(row,positionAmt='0.000') for row in rows]
        return rows
    v.query_futures_position_risk=once
    n=len(v.reqt); m._last_attempt_ms=None; m.request_read()
    D.run(s,v,v.t,v.t+1200,50000,20)
    print('PROV_STALE',side,'served',served,'before',before,'after',[o['c'] for o in T25._live_stops(v)],'requests',v.reqt[n:],'net',v.pos)
    assert served and abs(v.pos)==pytest.approx(.1)
    assert before <= {o['c'] for o in T25._live_stops(v)}
    assert v.stops() >= abs(v.pos)
