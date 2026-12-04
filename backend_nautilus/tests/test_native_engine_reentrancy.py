"""Reentrant Python inputs must not encounter a borrowed shared engine."""

import pytest

from backend_nautilus.native.engine_native import IndicatorEngine


class ReentrantFloat:
    def __init__(self, engine, value):
        self.engine = engine
        self.value = value

    def __float__(self):
        self.engine.key_table()
        return self.value


class ReentrantEvent(dict):
    def __init__(self, engine, **values):
        super().__init__(values)
        self.engine = engine

    def get(self, *args):
        self.engine.key_table()
        return super().get(*args)


def test_funding_seed_reentrant_get_matches_plain_input():
    engine = IndicatorEngine()
    plain = IndicatorEngine()
    event = dict(funding_rate=0.001, next_funding_time=28800000, timestamp=1800000)
    assert engine.funding_seed([ReentrantEvent(engine, **event)]) == plain.funding_seed([event])
    assert engine.funding_state() == plain.funding_state()


def test_oi_inject_reentrant_float_matches_plain_input():
    engine = IndicatorEngine()
    plain = IndicatorEngine()
    assert engine.oi_tracker_inject_live(ReentrantFloat(engine, 1000.0), 300000.0) == plain.oi_tracker_inject_live(1000.0, 300000.0)
    assert engine.oi_tracker_state() == plain.oi_tracker_state()


def test_oi_inject_claims_period_before_value_conversion_failure():
    engine = IndicatorEngine()

    class InvalidFloat:
        def __float__(self):
            engine.key_table()
            raise ValueError("bad OI")

    with pytest.raises(ValueError, match="bad OI"):
        engine.oi_tracker_inject_live(InvalidFloat(), 300000.0)
    assert engine.oi_tracker_inject_live(1000.0, 300000.0) == []
