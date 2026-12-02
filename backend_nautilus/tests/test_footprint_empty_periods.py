"""Footprint must retain the first trade after a period with no bar."""
import pytest
from backend_nautilus.tests.test_footprint_live_boundary import Actor, START, END, bar, tick
from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator
from backend_nautilus.indicators.orderflow.footprint_actor import NativeFootprintCalculator


@pytest.mark.parametrize('calculator', [FootprintCalculator, NativeFootprintCalculator])
def test_missing_bar_deadline_retains_trade_before_late_bar(calculator):
    actor = Actor(calculator)
    actor.on_trade_tick(tick(END + 300001, 95100))
    assert actor._calc._pending_count == 1
    actor.on_bar(bar(END))
    assert actor._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == 0
    actor.on_bar(bar(END + 300000))
    assert actor._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == 1
    assert actor._registry.get('footprint_profile_5m') == []


@pytest.mark.parametrize('calculator', [FootprintCalculator, NativeFootprintCalculator])
def test_retained_profiles_expire_after_five_minute_deadline(calculator):
    actor = Actor(calculator)
    actor.on_trade_tick(tick(START + 1))
    actor.on_bar(bar(END))
    actor.on_trade_tick(tick(END + 1200001))
    actor.on_bar(bar(END + 1500000))
    assert all(start + 300000 >= END + 1500000 - 300000
               for start in actor._calc._rolled_closed['5m'])


@pytest.mark.parametrize('calculator', [FootprintCalculator, NativeFootprintCalculator])
def test_retained_profiles_checkpoint_roundtrip(calculator):
    import io
    from backend_nautilus.backtest import state_checkpoint as ckpt
    actor = Actor(calculator)
    actor.on_trade_tick(tick(END + 1, 95100))
    actor.on_bar(bar(END + 300000))
    before = actor._calc._rolled_closed.copy()
    assert before['5m']
    buf = io.BytesIO()
    ckpt._Pickler(buf, registry=actor._registry, actors=[], snapper=object()).dump(actor._calc)
    buf.seek(0)
    actor._calc = ckpt._Unpickler(buf, registry=actor._registry, actors=[], snapper=None).load()
    assert actor._calc._rolled_closed == before
    actor.on_bar(bar(END))
    assert actor._registry.get('footprint_profile_5m') == []
    assert not actor._calc._rolled_closed['5m']


@pytest.mark.parametrize('calculator', [FootprintCalculator, NativeFootprintCalculator])
def test_trade_arrival_rollover_threshold(calculator):
    threshold = END + 600000
    actor = Actor(calculator)
    actor.on_trade_tick(tick(threshold))
    assert actor._calc._pending_by_tf['5m'][0]['timestamp'] == threshold
    actor.on_trade_tick(tick(threshold + 1, 95100))
    assert actor._calc._active['5m'].period_start_ms == threshold
    assert actor._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == 1
    assert '5m' not in actor._calc._pending_by_tf


@pytest.mark.parametrize('calculator', [FootprintCalculator, NativeFootprintCalculator])
def test_first_trade_after_empty_period_is_in_its_own_period(calculator):
    actor = Actor(calculator)
    actor.on_trade_tick(tick(START + 1))
    actor.on_bar(bar(END))
    actor.on_trade_tick(tick(END + 300001, 95100))
    actor.on_bar(bar(END + 600000))
    profile = actor._calc.get_all_indicators('5m')['footprint_profile_5m']
    assert [(row['price'], row['trade_count']) for row in profile] == [(95100, 1)]
