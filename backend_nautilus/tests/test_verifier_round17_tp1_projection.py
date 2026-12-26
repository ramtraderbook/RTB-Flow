from decimal import Decimal as Dcm

import pytest
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R


def cash(trades):
    return sum((1 if o['S'] == 'SELL' else -1) * Dcm(str(q)) * Dcm(str(px))
               - Dcm(str(q)) * Dcm(str(px)) * Dcm('0.0005') for _, _, o, q, px in trades)


@pytest.mark.parametrize('direction', ['LONG','SHORT'])
def test_real_tp1_then_stop_projection(tmp_path,direction):
    s,v = R._open(tmp_path,direction,16_500)
    target = R._targets(v)[0]
    before_count = dict(s._daily_count)
    before_cooldown = dict(s._last_signal_time)
    v.price(50000.0 + v.sign*510.0)
    R._run(s,v,17_500,50000.0)
    assert v.pos and any(o['c']==target['c'] for _,_,o,_,_ in v.trades)
    R._run(s,v,18_500,50000.0-v.sign*300.0)
    R._run(s,v,19_500)
    assert v.pos == 0
    rows = [t for t in s.native_trade_history if t['status']=='CLOSED']
    print('TP1',direction,'cash=',cash(v.trades),'rows=',[(r['id'],r['exit_reason'],r.get('is_partial'),r['entry_time'],r['exit_time'],r.get('entry_order_id'),r.get('exit_order_id'),r.get('entry_quantity'),r.get('opening_quantity'),r.get('remaining_quantity')) for r in rows])
    assert len(rows)==2
    assert sum(r['realized_pnl'] for r in rows) == pytest.approx(float(cash(v.trades)),abs=1e-8)
    assert s._daily_count == before_count and s._last_signal_time == before_cooldown
    assert rows[0]['exit_reason']=='take_profit_1' and rows[0]['is_partial']
    assert rows[1]['exit_reason']=='stop_loss' and not rows[1]['is_partial']
    assert [r['opening_quantity'] for r in rows] == pytest.approx([.1,.1])
