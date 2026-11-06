"""Strict refreshing projections through public actor callbacks."""
import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.depth.refreshing_actor import KEYS, RefreshingActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_pulling_actor import ID, OTHER, snapshot, tick

UNKNOWN = dict.fromkeys(KEYS)
EMPTY = dict(zip(KEYS, ([], False, None)))


def values(registry):
    return {key: registry.get(key) for key in KEYS}


def events(sides=('bid',), *, start=1000):
    yield snapshot(start)
    for offset in (1000, 2000, 3000):
        ms = start + offset
        for side in sides:
            yield tick(ms, price='100.01' if side == 'bid' else '101.01', qty='1',
                       side=AggressorSide.SELLER if side == 'bid' else AggressorSide.BUYER)
        yield snapshot(ms, bids=((100.01, 9 if 'bid' in sides else 10), (99.99, 2)),
                       asks=((101.01, 9 if 'ask' in sides else 10),))
        yield snapshot(ms + 100)


def deliver(actor, event):
    from nautilus_trader.model.data import TradeTick
    (actor.on_trade_tick if isinstance(event, TradeTick) else actor.on_data)(event)


def setup(**kwargs):
    registry = RegistryAdapter()
    registry.set('sat_on_bid', 'preserve-bid')
    registry.set('sat_on_offer', 'preserve-ask')
    return RefreshingActor(registry, ID, **kwargs), registry


@pytest.mark.parametrize('sides,direction', [(('bid',), 'BID'), (('ask',), 'ASK'),
                                            (('bid', 'ask'), None)])
def test_complete_projection_and_sat_ownership(sides, direction):
    actor, registry = setup()
    for event in events(sides):
        deliver(actor, event)
    expected_levels = [dict(price=100.01 if side == 'bid' else 101.01, side=side,
                            count=3, last_seen=4.1) for side in sorted(sides)]
    assert values(registry) == dict(zip(KEYS, (expected_levels, True, direction)))
    assert registry.get('sat_on_bid') == 'preserve-bid'
    assert registry.get('sat_on_offer') == 'preserve-ask'


def test_unknown_inactive_and_ttl_projection_do_not_extend_lifetime():
    actor, registry = setup()
    actor.on_data(snapshot(1000))
    assert values(registry) == UNKNOWN
    actor.on_data(snapshot(1100))
    assert values(registry) == EMPTY
    for event in events(start=2000):
        deliver(actor, event)
    before = values(registry)
    actor.on_data(snapshot(125100))  # Exactly120s since last refill5100.
    expected = dict(zip(KEYS, ([dict(price=100.01, side='bid', count=0, last_seen=5.1)],
                              True, 'BID')))
    assert values(registry) == expected
    assert before['refreshing_levels'][0]['count'] == 3
    actor.on_data(snapshot(125101))
    assert values(registry) == EMPTY


@pytest.mark.parametrize('bad', ['gap', 'no_data', 'flags', 'crossed', 'duplicate',
                                'length', 'overflow', 'late_trade', 'aggressor'])
def test_invalid_sources_clear_confirmation_and_require_fresh_seed(bad):
    actor, registry = setup(max_trades=1)
    for event in events():
        deliver(actor, event)
    assert registry.get('refreshing_active') is True
    if bad in ('late_trade', 'aggressor'):
        actor.on_trade_tick(tick(4000 if bad == 'late_trade' else 6000,
                                side=AggressorSide.NO_AGGRESSOR if bad == 'aggressor'
                                else AggressorSide.SELLER))
    else:
        incoming = snapshot(6000)
        if bad in ('gap', 'no_data'):
            incoming = snapshot(6000, **{bad: True})
        elif bad == 'flags':
            incoming.gap = 1
        elif bad == 'crossed':
            incoming = snapshot(6000, bids=((102, 1),))
        elif bad == 'duplicate':
            incoming = snapshot(6000, bids=((100, 1), (100, 2)))
        elif bad == 'length':
            incoming.bid_qtys.pop()
        else:
            actor.on_trade_tick(tick(5900))
            actor.on_trade_tick(tick(5901))
        actor.on_data(incoming)
    assert values(registry) == UNKNOWN
    actor.on_data(snapshot(7000))
    assert values(registry) == UNKNOWN
    actor.on_data(snapshot(7100))
    assert values(registry) == EMPTY
    for event in events(start=8000):
        deliver(actor, event)
    assert registry.get('refreshing_active') is True


def test_foreign_instrument_does_not_change_public_state():
    actor, registry = setup()
    for event in events():
        deliver(actor, event)
    before = values(registry)
    actor.on_data(snapshot(5000, instrument=OTHER, gap=True))
    actor.on_trade_tick(tick(5000, instrument=OTHER, side=AggressorSide.NO_AGGRESSOR))
    assert values(registry) == before
    actor.on_data(snapshot(124101))
    assert values(registry) == EMPTY


def test_disable_latches_unknown_and_lifecycle_resubscribes():
    class LifecycleActor(RefreshingActor):
        calls = None
        def subscribe_data(self, *args, **kwargs): self.calls.append(('data+', kwargs))
        def subscribe_trade_ticks(self, instrument): self.calls.append(('trades+', instrument))
        def unsubscribe_data(self, *args, **kwargs): self.calls.append(('data-', kwargs))
        def unsubscribe_trade_ticks(self, instrument): self.calls.append(('trades-', instrument))
    registry = RegistryAdapter()
    actor = LifecycleActor(registry, ID)
    actor.calls = []
    actor.on_start()
    assert actor.calls == [('data+', {'instrument_id': ID}), ('trades+', ID)]
    for event in events():
        deliver(actor, event)
    assert registry.get('refreshing_active') is True
    actor.disable()
    assert values(registry) == UNKNOWN
    for event in events(start=8000):
        deliver(actor, event)
    assert values(registry) == UNKNOWN
    actor.on_stop()
    assert actor.calls[-2:] == [('data-', {'instrument_id': ID}), ('trades-', ID)]
    actor.on_start()
    for event in events(start=16000):
        deliver(actor, event)
    assert registry.get('refreshing_active') is True
    actor.on_stop()
    assert values(registry) == UNKNOWN


def test_requires_an_instrument(capsys):
    with pytest.raises(ValueError, match='^instrument_id required$'):
        RefreshingActor(RegistryAdapter(), None)
    assert capsys.readouterr() == ('', '')
