"""S6/T25: a confirmed replacement must retire the original provisional stop."""
import pytest
from backend_nautilus.tests.test_verifier_round14_provisional import (
    assert_single, external, setup_case, step, stops,
)


@pytest.mark.parametrize('direction', ['LONG', 'SHORT'])
@pytest.mark.parametrize('path', ['missing', 'working'])
def test_provisional_resize_retires_original(tmp_path, direction, path):
    s, v, _m, ctl, _queries = setup_case(tmp_path, direction, path, foreign=True)
    step(s, v, 28000)
    assert_single(v, .04)
    old = stops(v)[0]['c']
    transitions = []
    algo = v.algo
    def observe(o, status, *a, **k):
        transitions.append((v.t, status, o['c'], len(stops(v))))
        return algo(o, status, *a, **k)
    v.algo = observe
    external(v, 'web_growth', .03)
    step(s, v, 40000)
    resting = [(o['c'], o['q']) for o in stops(v)]
    ctl['down'] = False
    step(s, v, 62000)
    print('RESIZE', direction, path, 'transitions', transitions, 'before authority', resting, 'after authority', [(o['c'], o['q']) for o in stops(v)])
    assert len(resting) == 1 and resting[0][0] != old and resting[0][1] == pytest.approx(.07), resting
    assert abs(v.pos) == pytest.approx(.07) and not stops(v) and not v.req['close']
