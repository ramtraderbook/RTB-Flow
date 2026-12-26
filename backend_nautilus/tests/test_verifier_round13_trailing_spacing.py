"""S23: a successful queued retry consumes the same move slot as a grid dispatch."""
from __future__ import annotations

import pytest
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round12 as R12


@pytest.mark.parametrize('direction', ['LONG', 'SHORT'])
def test_queued_trailing_retry_spaces_next_price_move(tmp_path, direction):
    s, v, sign = R12._session(tmp_path, direction, trailing=True)
    D.enter(s, v)
    D.run(s, v, 1010, 2300, 50_000.0, 50)
    owner = s._protection_owner()
    primary = owner._order(s._bracket_sl_id)
    assert primary is not None
    old_level = float(primary.trigger_price)
    armed_at = v.t
    # Model successful dispatch of the queued move that had previously been
    # refused. Strategy's grid is deliberately not the caller of this dispatch.
    assert owner._submit_replacement_stop(
        primary, abs(v.pos), trigger_price=old_level + sign * 5,
        trailing=True, now_ms=D.B + armed_at,
    )
    v.pump()  # flush the same exchange millisecond before advancing simulated time
    D.run(s, v, v.t, armed_at + 1_000, 50_000.0 + sign * 65, 50)
    same_side = 'SELL' if sign > 0 else 'BUY'
    moves = [(t, float(v.o[c]['sp'])) for t, kind, c in v.reqt if kind == 'stop'
             and c in v.o and v.o[c]['S'] == same_side and t >= armed_at]
    assert moves and moves[0][0] == armed_at
    assert all(t - armed_at >= 1000 for t, px in moves[1:] if px != moves[0][1]), moves
    assert v.stops() + 1e-9 >= abs(v.pos) > 0
    D.run(s, v, v.t, armed_at + 1600, 50_000.0 + sign * 80, 50)
    assert any(o.get('algo') and o['live'] and o['S'] == same_side
               and (o['sp'] - old_level) * sign > 5 for o in v.o.values())
