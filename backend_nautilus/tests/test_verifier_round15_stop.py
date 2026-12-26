"""Independent T27 stop regressions from round 15: a delayed replacement."""
from __future__ import annotations

import pytest

from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests.test_verifier_round14_provisional import (
    assert_single,
    external,
    setup_case,
    step,
    stops,
)


@pytest.mark.parametrize('side', ('LONG', 'SHORT'))
def test_own_proof_does_not_cancel_only_accepted_stop_before_replacement(tmp_path, side):
    # The real adapter receives the original LOST own fill precisely while
    # the replacement submit is held in the local venue double.
    s, v, rec, ctl, _ = setup_case(tmp_path, side, 'missing')
    step(s, v, 28000)
    assert_single(v, .04)
    first = stops(v)[0]
    original_id, _, original, original_qty, original_px = v.trades[0]
    submit = v.new_algo_order
    seen = []
    def monitor(_):
        if seen and abs(v.pos) >= .04 and rec.entry_hold_reason() != 'mass_status_order_identity_unproved' and not v.stops():
            seen[0]['uncovered'].append(v.t)
    async def delayed(**kw):
        if not seen and float(kw['quantity']) > .04:
            seen.append(dict(t=v.t, uncovered=[]))
            ctl.update(down=False, release_stream=True)
            v.otu(original, 'TRADE', 'FILLED', original_qty, original_px, original_id)
            gate = v.loop.create_future()
            def release():
                gate.set_result(None)
                v.pump()
            v.at(7000, release)
            await gate
        return await submit(**kw)
    v.new_algo_order = delayed
    external(v, 'web_growth', .03)
    rec.request_read()
    step(s, v, 50000, audit=monitor)
    print('own_during_replace', side, first['c'], seen, v.reqt, v.pos, v.stops(), flush=True)
    assert seen
    assert not seen[0]['uncovered'], seen[0]['uncovered'][:10]
    assert_single(v, .07)


@pytest.mark.parametrize('side', ('LONG', 'SHORT'))
@pytest.mark.parametrize('refused', (False, True))
def test_proved_hand_before_pending_replacement_reaches_venue(tmp_path, side, refused):
    s, v, rec, ctl, _ = setup_case(tmp_path, side, 'working')
    step(s, v, 28000)
    assert_single(v, .04)
    submit = v.new_algo_order
    seen = []
    proofs = []
    async def delayed(**kw):
        if not seen and float(kw['quantity']) > .04:
            cid = kw['client_algo_id']; seen.append((cid, v.t))
            ctl.update(down=False, release_stream=True)
            own = next(o for o in v.o.values() if not o['r'] and not o['c'].startswith('web_'))
            v.end(own, 'EXPIRED')
            gate = v.loop.create_future()
            def prove_terminal_own_order():
                assert rec._ambiguous_entry_resolved_without_fills()
                assert cid not in v.o
                proofs.append(v.t)
                rec.resolve_order_identity('foreign', D.B + v.t)
            def release():
                gate.set_result(None)
                v.pump()
            v.at(250, prove_terminal_own_order)
            v.at(14000, release)
            await gate
            if refused:
                v.fail['stop'] = lambda x: D.err(-2021, 'Order would immediately trigger') if x == cid else None
        return await submit(**kw)
    v.new_algo_order = delayed
    external(v, 'web_growth', .03)
    rec.request_read()
    step(s, v, 85000)
    owner = rec._provisional_owner()
    print('hand_before_submit', side, refused, seen, proofs, v.pos, v.stops(), v.reqt,
          owner.provisional_stop_status(), v.exc, flush=True)
    assert seen and proofs and not v.exc
    assert abs(v.pos) == pytest.approx(.07)
    assert not stops(v) and not v.req['close']
    assert not owner.provisional_stop_status()
