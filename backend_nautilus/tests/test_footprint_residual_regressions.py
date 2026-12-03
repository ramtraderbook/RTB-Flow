"""Footprint cold-start, stale-bar and delayed-publication regressions."""
import pytest
from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator
from backend_nautilus.indicators.orderflow.footprint_actor import NativeFootprintCalculator
from backend_nautilus.tests.test_footprint_live_boundary import Actor, START, bar, tick

P = 300_000
CALCULATORS = [FootprintCalculator, NativeFootprintCalculator]


@pytest.mark.parametrize('cls', CALCULATORS)
@pytest.mark.parametrize('offset', [0, 1])
def test_cold_leading_gap_preserves_first_occupied_profile(cls, offset):
    cold, warm = Actor(cls), Actor(cls)
    warm.on_bar(bar(START+P))
    warm.on_bar(bar(START+2*P))
    for actor in (cold, warm):
        actor.on_trade_tick(tick(START+2*P+offset, 97000))
        actor.on_bar(bar(START+3*P))
    expected = warm._registry.get('footprint_profile_5m')
    assert sum(x['trade_count'] for x in expected) == 1
    assert cold._registry.get('footprint_profile_5m') == expected


@pytest.mark.parametrize('cls', CALCULATORS)
def test_old_bar_cannot_rewind_or_replace_newer_vpoc(cls):
    actor = Actor(cls)
    for n in range(3):
        actor.on_trade_tick(tick(START+n*P+1, 95000+n*100))
        actor.on_bar(bar(START+(n+1)*P))
    before = actor._registry.get('footprint_vpoc_5m')
    active = actor._calc._active['5m'].period_start_ms
    actor.on_bar(bar(START+P))
    assert actor._calc._active['5m'].period_start_ms == active
    actor.on_trade_tick(tick(START+P+1, 94000))
    actor.on_bar(bar(START+2*P))
    assert actor._registry.get('footprint_vpoc_5m') == before
    assert actor._calc._active['5m'].period_start_ms == active


@pytest.mark.parametrize('cls', CALCULATORS)
@pytest.mark.parametrize('count', [1, 6])
def test_delayed_bar_publishes_recovered_live_profile(cls, count):
    live, replay = Actor(cls), Actor(cls)
    ts = START+3*P+1000
    for n in range(count):
        live.on_trade_tick(tick(ts+n*1000, 97000+n*10))
    for n in (1, 2, 3):
        live.on_bar(bar(START+n*P))
        replay.on_bar(bar(START+n*P))
    live.on_bar(bar(START+3*P, '15m'))
    replay.on_bar(bar(START+3*P, '15m'))
    for n in range(count):
        replay.on_trade_tick(tick(ts+n*1000, 97000+n*10))
    key = 'footprint_live_trade_count_15m'
    assert live._calc.get_live_indicators('15m')[key] == replay._calc.get_live_indicators('15m')[key] == count
    assert live._registry._store == replay._registry._store
    assert 'footprint_live_profile_15m' not in live._registry._store
