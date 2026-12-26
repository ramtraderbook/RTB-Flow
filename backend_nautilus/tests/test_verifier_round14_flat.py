"""S6/S19/S24: resting provisional stop is removed after independent flat proof."""
import pytest
from backend_nautilus.tests.test_verifier_round14_provisional import (
    assert_single, external, setup_case, step, stops,
)


@pytest.mark.parametrize('direction', ['LONG', 'SHORT'])
@pytest.mark.parametrize('path', ['missing', 'working'])
def test_provisional_stop_removed_when_manually_flat_with_order_queries_down(tmp_path, direction, path):
    s, v, _m, ctl, _queries = setup_case(tmp_path, direction, path, foreign=True)
    step(s, v, 28000)
    assert_single(v, .04)
    external(v, 'web_manual_flat', .04, reduce=True)
    samples = []
    step(s, v, 60000, audit=lambda t: samples.append(t) if stops(v) else None)
    print('FLAT', path, direction, 'last_resting', samples[-1] if samples else None, 'now', v.t)
    assert ctl['down'] and not v.pos and not stops(v) and not v.req['close']
