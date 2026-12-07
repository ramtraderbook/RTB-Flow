"""Lazy VP publication must match eager publication at every registry read."""
from datetime import datetime, timezone
from types import SimpleNamespace

from backend_nautilus.backtest.state_checkpoint import actor_names, capture_state, restore_state
from backend_nautilus.indicators.general.volume_profile_actor import VolumeProfileActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_volume_profile_parity import _make_trade_tick


def test_lazy_matches_eager_across_throttle_rollovers_and_checkpoint():
    registries = [RegistryAdapter(), RegistryAdapter()]
    actors = [VolumeProfileActor(registries[0], lazy=False), VolumeProfileActor(registries[1], lazy=True)]
    bars = [dict(high=p, low=p, close=p, volume=1.0) for p in (100.0, 110.0, 120.0)]
    for actor in actors:
        actor._calc.update_from_klines_1h(bars)
        actor._calc.update_from_klines_1d(bars)
    start = int(datetime(2026, 8, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp() * 1000)
    offsets = (0, 100, 249, 250, 251, 500, 1000, 1250, 180000, 86400000, 604800000)
    for i, offset in enumerate(offsets):
        tick = _make_trade_tick((100.0, 110.0, 120.0)[i % 3], 1.0, bool(i % 2), (start + offset) * 1_000_000)
        for actor in actors:
            actor.on_trade_tick(tick)
        if i in (0, 2, 4, 7, 8, 10):
            assert registries[1].get('vpoc_4h') == registries[0].get('vpoc_4h')
            assert dict(registries[1]._store) == dict(registries[0]._store)
        if i == 5:
            snap = SimpleNamespace()
            payload = capture_state([actors[1]], registries[1], snap)
            restored_registry = RegistryAdapter()
            restored = VolumeProfileActor(restored_registry, lazy=True)
            restore_state(payload, [restored], restored_registry, SimpleNamespace(), expected_actor_names=actor_names([actors[1]]))
            actors[1], registries[1] = restored, restored_registry
