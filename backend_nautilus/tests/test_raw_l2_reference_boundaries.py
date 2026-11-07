"""Fronteras de referencia: no son retiros de liquidez del mercado."""
import importlib

import pytest

from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_pulling_actor import ID, snapshot

FAMILIES = (
    ('pulling', 'PullingActor', 'PULLING_KEYS'),
    ('flipping', 'FlippingActor', 'KEYS'),
    ('ltht', 'LTHTActor', 'KEYS'),
    ('spoofing', 'SpoofingActor', 'KEYS'),
    ('passive_absorption', 'PassiveAbsorptionActor', 'KEYS'),
    ('pay_movement', 'PayMovementActor', 'KEYS'),
    ('refreshing', 'RefreshingActor', 'KEYS'),
)


def make_actor(family):
    module, name, keys = family
    source = importlib.import_module(f'backend_nautilus.indicators.depth.{module}_actor')
    registry = RegistryAdapter()
    return getattr(source, name)(registry, ID), registry, getattr(source, keys)


@pytest.mark.parametrize('family', FAMILIES)
@pytest.mark.parametrize('marker', [True, 'invalid'])
def test_boundary_clears_all_published_values_and_reseeds(family, marker):
    actor, registry, keys = make_actor(family)
    actor.on_data(snapshot(1000))
    actor.on_data(snapshot(1100))
    assert any(registry.get(key) is not None for key in keys)
    boundary = snapshot(1200, bids=((100.01, 10),))
    # Assignment lets the baseline exercise behavior, not fail on a new keyword.
    boundary.reseed = marker
    actor.on_data(boundary)
    assert {key: registry.get(key) for key in keys} == dict.fromkeys(keys)
    actor.on_data(snapshot(1300, bids=((100.01, 10),)))
    assert {key: registry.get(key) for key in keys} == dict.fromkeys(keys)
    actor.on_data(snapshot(1400, bids=((100.01, 10),)))
    fresh, fresh_registry, _ = make_actor(family)
    fresh.on_data(snapshot(1300, bids=((100.01, 10),)))
    fresh.on_data(snapshot(1400, bids=((100.01, 10),)))
    assert {key: registry.get(key) for key in keys} == {
        key: fresh_registry.get(key) for key in keys
    }


def test_ordinary_withdrawal_remains_pulling():
    actor, registry, _ = make_actor(FAMILIES[0])
    actor.on_data(snapshot(1000))
    actor.on_data(snapshot(1100, bids=((100.01, 10),)))
    assert registry.get('pulling_bid_volume_5m') == 2
    assert registry.get('pulling_bid_count_5m') == 1
    assert registry.get('pulling_direction_signal') == 'BEARISH'


def test_boundary_serialization_and_old_dictionary_default():
    original = snapshot(1000)
    assert original.reseed is False
    original.reseed = True
    restored = RawL2Snapshot.from_dict(original.to_dict())
    assert restored.reseed is True
    old_dictionary = original.to_dict()
    old_dictionary.pop('reseed')
    assert RawL2Snapshot.from_dict(old_dictionary).reseed is False


def test_layering_boundary_is_not_hidden_by_publish_throttle():
    registry = RegistryAdapter()
    actor = LayeringActor(registry, ID)
    bids = tuple((100 - i, 10 if i < 3 else 1) for i in range(10))
    actor.on_data(snapshot(1000, bids=bids))
    boundary = snapshot(1100)
    boundary.reseed = True
    actor.on_data(boundary)
    fresh_registry = RegistryAdapter()
    fresh = LayeringActor(fresh_registry, ID)
    fresh.on_data(snapshot(1100, gap=True))
    for key in ('layering_signal', 'layering_dynamic_active', 'layering_static_bid',
                'layering_static_ask', 'layering_static_bid_levels', 'layering_static_ask_levels',
                'layering_static_bid_qty', 'layering_static_ask_qty', 'layering_dynamic_side',
                'layering_dynamic_direction', 'layering_dynamic_moves'):
        assert registry.get(key) == fresh_registry.get(key)
