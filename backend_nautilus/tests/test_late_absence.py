"""S6/S25: an absence read cannot end an entry still inside the request window."""
import asyncio
import pytest
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8

@pytest.mark.parametrize('side', ['LONG', 'SHORT'])
def test_submit_in_flight_is_not_absent_on_a_read(tmp_path, side):
    strategy, venue = R8._make(tmp_path, side, cool=10**7, eo='limit_fok', entry=[(5,.1)])
    submit = venue.new_order
    async def delayed_submit(**kwargs):
        if kwargs.get('reduce_only') != 'True':
            fut = venue.loop.create_future()
            venue.at(2300, lambda: fut.set_result(None))
            await fut
        return await submit(**kwargs)
    venue.new_order = delayed_submit
    D.enter(strategy, venue)
    D.run(strategy, venue, venue.t, 3500, 50000, 25)
    assert abs(venue.pos) == pytest.approx(.1)
    assert venue.stops() == pytest.approx(.1), (venue.reqt, [str(o) for o in venue.cache.orders()])
    assert float(venue.pf.net_position(venue.inst.id)) == pytest.approx(venue.pos)
    assert len(strategy.native_trade_history) == 1
