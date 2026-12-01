import pytest

from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
from backend_nautilus.registry.adapter import RegistryAdapter


def test_new_extremes_included_in_both_windows():
    registry = RegistryAdapter()
    actor = OITrackerActor(registry=registry, date_from_ms=0)
    for i in range(12):
        actor.inject_oi_live(100.0 + i, 1_800_000_000_000 + i * 1_800_000)
    actor.inject_oi_live(200.0, 1_800_000_000_000 + 12 * 1_800_000 + 300_000)
    assert registry.get('oi_percentile_24h') == 100.0
    assert registry.get('oi_percentile_week') == 100.0
    actor.inject_oi_live(50.0, 1_800_000_000_000 + 12 * 1_800_000 + 600_000)
    assert registry.get('oi_percentile_24h') == 0.0
    assert registry.get('oi_percentile_week') == 0.0


def test_empty_single_constant_and_week_degradation():
    registry = RegistryAdapter()
    actor = OITrackerActor(registry=registry, date_from_ms=0)
    assert registry.get('oi_percentile_24h') is None
    assert registry.get('oi_percentile_week') is None
    for i in range(12):
        actor.inject_oi_live(100.0, 1_800_000_000_000 + i * 1_800_000)
        assert registry.get('oi_percentile_24h') == 50.0
        assert registry.get('oi_percentile_week') == (50.0 if i >= 9 else None)
