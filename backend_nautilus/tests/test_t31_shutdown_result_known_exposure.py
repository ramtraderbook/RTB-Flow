"""S26: shutdown must not book complete if known own exposure remains naked."""
import pytest
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8
from scripts.run_live_nautilus import _wait_for_shutdown_close_booking

@pytest.mark.parametrize('side',['LONG','SHORT'])
def test_known_fill_with_unresolved_remainder_is_not_complete_without_stop(tmp_path,side):
    s,v=R8._make(tmp_path,side,cool=10**7,eo='limit_ioc',entry=[(5,.04),(8,.06)])
    # One slice trades and reports. The remainder is still in flight, its
    # query cannot establish ownership, and no protective request is accepted.
    v.fail['stop']=D.err(-1008,'busy')
    v.fail['close']=D.err(-1008,'busy')
    v.drop=lambda m:m["e"]=="ORDER_TRADE_UPDATE" and m["o"]["X"]=="FILLED"
    D.enter(s,v)
    v.run_to(1125); v.pump()
    assert abs(v.pos)==pytest.approx(.10) and v.stops()==0
    async def lookup_delayed(*args,**kwargs):
        raise TimeoutError("order status unavailable")
    v.query_order=v.query_algo_order=lookup_delayed
    rec=s._live_mass_status_reconciler
    # Enter the same identity hold as the reconciler would when position truth
    # arrives without a matching order answer. No orders/fills are mocked here.
    cid=next(cid for _,kind,cid in v.reqt if kind=="entry")
    rec._enter_provisional_ambiguity(D.B+v.t,v.pos,entry_cid=cid)
    s.stop(); v.pump()
    assert s._shutdown_leave_unresolved_identity() is not None
    assert abs(float(v.pf.net_position(v.inst.id)))==pytest.approx(.04)
    assert v.stops()==0
    queried=s._shutdown_close_needs_booking()
    reason=_wait_for_shutdown_close_booking(s,wait_s=0)
    print('SHUTDOWN_RESULT',side,'needs_booking',queried,'pending',getattr(s,"_native_result_incomplete_reason",None),'result',reason,'pos',v.pos,'stop',v.stops(),flush=True)
    assert reason and 'shutdown_close_not_booked' in reason
