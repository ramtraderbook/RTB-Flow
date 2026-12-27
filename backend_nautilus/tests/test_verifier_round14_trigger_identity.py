"""S6/S19/S24: a triggered provisional stop resolves once identity service is back."""
import pytest
from backend_nautilus.tests.test_verifier_round14_provisional import (
    assert_single, setup_case, step, stops,
)


@pytest.mark.parametrize('direction', ['LONG', 'SHORT'])
@pytest.mark.parametrize('path', ['missing', 'working'])
def test_provisional_trigger_resolves_after_lookup_recovers(tmp_path, direction, path):
    s, v, m, ctl, _queries = setup_case(tmp_path, direction, path)
    step(s, v, 28000)
    assert_single(v, .04)
    stop = stops(v)[0]
    step(s, v, 6000, stop['sp'] - v.sign * 2.)
    assert not v.pos and not stops(v) and not v.req['close']
    assert m.entry_hold_reason()
    ctl['down'] = False
    ctl['release_stream'] = True
    if path == 'working':
        own = next(o for o in v.o.values() if not o['r'] and not o['c'].startswith('web_'))
        assert own['z'] == 0
        v.end(own, 'EXPIRED')
    step(s, v, 110000, stop['sp'] - v.sign * 2.)
    closed = [x for x in s.native_trade_history if x.get('status') == 'CLOSED']
    expected_cash = sum((1 if o['S'] == 'SELL' else -1) * q * px - q * px * .0005
                        for _, _, o, q, px in v.trades)
    print('TRIGGER_RESOLVE', path, direction, m.entry_hold_reason(),
          len(closed), s._native_current_equity, expected_cash, v.t)
    assert not v.pos and not stops(v) and not v.req['close']
    assert not m.entry_hold_reason()
    if path == 'missing':
        assert len(closed) == 1
        assert closed[0]['realized_pnl'] == pytest.approx(expected_cash, abs=.01)
    else:
        assert not closed
