"""Footprint conservation with bars emitted for empty periods."""
import io
import pytest
from backend_nautilus.tests.test_footprint_live_boundary import Actor, START, END, bar, tick
from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator
from backend_nautilus.indicators.orderflow.footprint_actor import NativeFootprintCalculator


@pytest.mark.parametrize('calculator', [FootprintCalculator, NativeFootprintCalculator])
def test_first_trade_after_empty_period_is_in_its_own_period(calculator):
    actor = Actor(calculator)
    actor.on_trade_tick(tick(START + 1))
    actor.on_bar(bar(END))
    actor.on_bar(bar(END + 300000))
    actor.on_trade_tick(tick(END + 300001, 95100))
    actor.on_bar(bar(END + 600000))
    profile = actor._calc.get_all_indicators('5m')['footprint_profile_5m']
    assert [(row['price'], row['trade_count']) for row in profile] == [(95100, 1)]


@pytest.mark.parametrize('calculator', [FootprintCalculator, NativeFootprintCalculator])
def test_checkpoint_mid_gap_preserves_subsequent_trade(calculator):
    from backend_nautilus.backtest import state_checkpoint as ckpt
    actor = Actor(calculator)
    actor.on_trade_tick(tick(START+1))
    actor.on_bar(bar(END))
    buf = io.BytesIO()
    ckpt._Pickler(buf, registry=actor._registry, actors=[], snapper=object()).dump(actor._calc)
    buf.seek(0)
    actor._calc = ckpt._Unpickler(buf, registry=actor._registry, actors=[], snapper=None).load()
    actor.on_bar(bar(END+300000))
    actor.on_trade_tick(tick(END+300001, 95100))
    actor.on_bar(bar(END+600000))
    profile = actor._calc.get_all_indicators('5m')['footprint_profile_5m']
    assert [(row['price'], row['trade_count']) for row in profile] == [(95100, 1)]
