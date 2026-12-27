"""S19: test the actual in-flight guard, without periodic mass-status rescuing it."""
import pytest
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8


@pytest.mark.parametrize('direction', ['LONG', 'SHORT'])
def test_guard_releases_authoritative_absence(tmp_path, direction):
    s, v = R8._make(tmp_path, direction, cool=10**7)
    s._poll_live_mass_status = lambda *a, **k: None
    async def lost_submit(**_k):
        await v.loop.create_future()
    v.new_order = lost_submit
    q = v.query_order
    normal_absent_at = []
    async def not_found(*a, **k):
        normal_absent_at.append(v.t)
        return await q(*a, **k)
    v.query_order = not_found
    D.enter(s, v)
    R8._run(s, v, 1800)
    order = next(o for o in v.cache.orders() if not o.is_reduce_only)
    for _ in range(25):
        R8._run(s, v, v.t + 4000)
        if order.is_closed:
            break
        task = v.loop.create_task(v.ee._check_inflight_orders())
        R8._run(s, v, v.t + 500)
        assert task.done() and task.exception() is None
    print('GUARD', direction, v.t, str(order.status), normal_absent_at, flush=True)
    assert normal_absent_at and order.is_closed and v.t <= 115000
