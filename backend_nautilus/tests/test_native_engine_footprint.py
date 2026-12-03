"""Ordered Footprint actor parity on boundary and recovery tapes."""
import pickle

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.tests.test_footprint_live_boundary import Actor, START, bar, tick

P = 300_000


class RecordingRegistry:
    def __init__(self):
        self.writes = []

    def set(self, key, value):
        self.writes.append((key, value))


@pytest.mark.parametrize('events', [
    [('t', 1), ('b', P, '5m'), ('t', P + 1), ('b', 3*P, '15m'), ('b', 12*P, '1h')],
    # Copies pending for both 5m and 15m; missing long bar expires at next 5m close.
    [('t', 3*P + 1), ('b', P, '5m'), ('b', 2*P, '5m'), ('b', 3*P, '5m'), ('b', 4*P, '5m')],
    # First occupied period after a leading gap.
    [('t', 2*P + 1), ('b', 3*P, '5m')],
    # A stale bar must not rewind the active period or overwrite the VPOC.
    [('t', 1), ('b', P, '5m'), ('t', P + 1), ('b', 2*P, '5m'), ('b', P, '5m')],
    # Recover deferred trades and republish at the last live publication time.
    [('t', 3*P + 1000), ('t', 3*P + 2000), ('b', P, '5m'), ('b', 2*P, '5m'), ('b', 3*P, '5m'), ('b', 3*P, '15m')],
])
def test_ordered_actor_writes_and_checkpoint(events):
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    for i, event in enumerate(events):
        reference._registry.writes.clear()
        if event[0] == 't':
            value = tick(START + event[1], 95000 + 10 * i)
            reference.on_trade_tick(value)
            writes = native.footprint_on_trade(value.ts_event, float(value.price), float(value.size),
                                                value.aggressor_side == AggressorSide.SELLER)
        else:
            value = bar(START + event[1], event[2])
            reference.on_bar(value)
            writes = native.footprint_on_bar(event[2], value.ts_event, float(value.close))
        assert writes == reference._registry.writes
        if i == 1:
            native = pickle.loads(pickle.dumps(native))


def test_zero_timestamp_writes_match_actor():
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(0)
    reference.on_trade_tick(value)
    assert native.footprint_on_trade(0, float(value.price), float(value.size), False) == reference._registry.writes


def test_publication_throttle_matches_actor():
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    for offset in (1, 500, 1001, 1002, 2001):
        value = tick(START + offset)
        reference._registry.writes.clear()
        reference.on_trade_tick(value)
        assert native.footprint_on_trade(value.ts_event, float(value.price), float(value.size), False) == reference._registry.writes


def test_live_rounding_matches_cpython():
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(START + 1234)
    value.size = 0.1234565
    reference.on_trade_tick(value)
    assert native.footprint_on_trade(value.ts_event, float(value.price), float(value.size), False) == reference._registry.writes


def test_nan_price_raises_like_actor():
    reference = Actor(FootprintCalculator)
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(START + 1, float('nan'))
    with pytest.raises(ValueError):
        reference.on_trade_tick(value)
    with pytest.raises(ValueError):
        native.footprint_on_trade(value.ts_event, float('nan'), 1.0, False)
