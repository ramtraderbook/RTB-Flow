"""S20: compare the ledger to executions when the target races a sliced stop."""
import pytest
from backend_nautilus.tests import test_verifier_round8 as R
from backend_nautilus.tests.test_verifier_round17_tp1_projection import cash


@pytest.mark.parametrize('direction',['LONG','SHORT'])
def test_stop_slices_interleave_with_target(tmp_path,direction):
    s,v=R._make(tmp_path,direction,cool=10**7,eo='market',entry=[(5,.1)],lat=20,ack=20)
    from backend_nautilus.tests import _t9_live_venue_double as D
    D.enter(s,v)
    R._run(s,v,16_500)
    target=R._targets(v)[0]
    stop=next(o for o in v.o.values() if o.get('algo') and o.get('live') and not o.get('oid'))
    v.stop_plan=lambda q:[(4,.02),(104,q-.02)]
    # The target matched after the first stop slice and before its final slice.
    def target_match():
        previous=v.px
        v.px=target['p']
        v.fill(target,.03)
        v.px=previous
    v.at(5,target_match)
    v.trigger(stop)
    v.run_to(v.t+160)
    R._run(s,v,v.t+1_000)
    assert v.pos == 0
    executions=[(o['c'],qty) for _,_,o,qty,_ in v.trades]
    assert executions[1:] == [(stop['c'],.02),(target['c'],.03),(stop['c'],.05)]
    rows=[row for row in s.native_trade_history if row['status']=='CLOSED']
    print('INTERLEAVED',direction,executions,cash(v.trades),[(r['exit_reason'],r['exit_fill_quantity'],r['realized_pnl']) for r in rows])
    assert sum(r['realized_pnl'] for r in rows) == pytest.approx(float(cash(v.trades)),abs=1e-8)
    assert sorted((r['exit_client_order_id'],r['exit_fill_quantity']) for r in rows)==sorted([(stop['c'],.07),(target['c'],.03)])

    assert [r['exit_client_order_id'] for r in rows]==[target['c'],stop['c']]
    assert [r['is_partial'] for r in rows]==[True,False]
