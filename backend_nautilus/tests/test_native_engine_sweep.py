"""Sweep engine parity against the production actor on synthetic tapes."""
import pickle

import pytest
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.orderflow.sweep import SweepDetector
from backend_nautilus.indicators.orderflow.sweep_actor import SweepActor, SweepSnapshot, INSTRUMENT_ID_STR
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.tests.test_footprint_live_boundary import START, bar, tick

P = 300_000


class Registry:
    def __init__(self):
        self.writes = []

    def set(self, key, value):
        self.writes.append((key, value))


def pair():
    registry = Registry()
    actor = SweepActor(registry)
    actor.publish_data = lambda *args: None
    engine = IndicatorEngine()
    engine.sweep_seed(START)
    return actor, registry, engine


def trade(actor, registry, engine, timestamp, price, seller=False):
    value = tick(timestamp, price)
    value.size = 0.02
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    registry.writes.clear()
    actor.on_trade_tick(value)
    assert_writes_equal(engine.sweep_on_trade(value.ts_event, float(value.price), float(value.size), seller), registry.writes)


def close(actor, registry, engine, timestamp, tf='5m'):
    value = bar(timestamp, tf)
    registry.writes.clear()
    actor.on_bar(value)
    assert_writes_equal(engine.sweep_on_bar(tf, value.ts_event, float(value.close)), registry.writes)
    return value


@pytest.mark.parametrize("builder", ["registered", "raw"])
def test_registered_builder_sweep_start_and_tape(monkeypatch, tmp_path, builder):
    from backend_nautilus.backtest import engine_runner
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.registry.adapter import RegistryAdapter
    from nautilus_trader.model.identifiers import InstrumentId

    instrument = InstrumentId.from_str(INSTRUMENT_ID_STR)
    results = []
    for selection in ("", "sweep"):
        monkeypatch.setenv("RTB_NATIVE_ENGINE", selection)
        if builder == "registered":
            registry, bars, ticks = engine_runner.build_registry_and_actors(tmp_path, START, instrument)
            actors = bars + ticks
        else:
            registry = RegistryAdapter()
            actors, _ = engine_runner.build_raw_actors_and_strategy(
                registry, tmp_path, instrument, START, str(tmp_path), BacktestConfig(strategy_file=""))
        actor = next(a for a in actors if (isinstance(a, SweepActor) and not isinstance(a, NativeEngineActor))
                     or (isinstance(a, NativeEngineActor) and a._native_slot == "sweep"))
        if builder == "raw":
            clock, msgbus, cache, portfolio = engine_runner._make_kernel_stubs("SWEEP-TEST")
            actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
        actor.publish_data = lambda *_: None
        actor.on_start()
        writes = []
        original_set = registry.set
        def record(key, value):
            writes.append((key, value))
            original_set(key, value)
        registry.set = record
        for offset, price in [(1, 95000), (2, 95010), (3, 95020), (251, 95020)]:
            item = tick(START + offset, price)
            item.size = 0.02
            item.aggressor_side = AggressorSide.BUYER
            actor.on_trade_tick(item)
        actor.on_bar(bar(START + P, "5m"))
        results.append(writes)
    assert results[0]
    assert_writes_equal(results[1], results[0])


def test_strict_comparison_rejects_types_and_signed_zero():
    assert_writes_equal([('x', {'a': [float('nan')]})], [('x', {'a': [float('nan')]})])
    with pytest.raises(AssertionError):
        assert_writes_equal([('x', [True])], [('x', [1])])
    with pytest.raises(AssertionError):
        assert_writes_equal([('x', [-0.0])], [('x', [0.0])])


def test_ordered_writes_at_throttle_boundary():
    actor, registry, engine = pair()
    for offset in (0, 249, 250, 251, 499, 500):
        trade(actor, registry, engine, START + offset, 95000)


def test_bidirectional_sweeps_and_follow_through():
    actor, registry, engine = pair()
    for offset, price, seller in [(1, 95000, False), (2, 95010, False), (3, 95020, False),
                                  (2001, 95020, True), (2002, 95010, True), (2003, 95000, True)]:
        trade(actor, registry, engine, START + offset, price, seller)
    assert [s['direction'] for s in actor._calc._recent_sweeps] == ['BUY', 'SELL']
    for i in range(1, 5):
        close(actor, registry, engine, START + i * P)
    assert actor._calc._ft_last['5m'] is not None


@pytest.mark.parametrize('tf,period', [('5m', P), ('15m', 3*P), ('1h', 12*P)])
def test_window_histories(tf, period):
    actor, registry, engine = pair()
    for offset, price in [(1, 95000), (2, 95010), (3, 95020)]:
        trade(actor, registry, engine, START + offset, price)
    for i in range(1, 7):
        close(actor, registry, engine, START + i * period, tf)
    assert len(actor._calc._snap_history[tf]) == 6


def test_bar_snapshot_constructor_arguments(monkeypatch):
    from backend_nautilus.indicators.orderflow import sweep_actor as source
    actor, registry, engine = pair()
    captured = []
    class CaptureSnapshot(SweepSnapshot):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)
    monkeypatch.setattr(source, 'SweepSnapshot', CaptureSnapshot)
    trade(actor, registry, engine, START + 1, 95000)
    value = close(actor, registry, engine, START + P)
    state = engine.sweep_state()
    expected = dict(instrument_id=INSTRUMENT_ID_STR, ts_event=value.ts_event,
                    ts_init=value.ts_init, indicators=state, tf='5m')
    assert captured == [expected]


def test_nan_origin_follow_through_matches_actor():
    import math
    actor, registry, engine = pair()
    for offset, price in [(1, 95000), (2, 95010), (3, 95020)]:
        trade(actor, registry, engine, START + offset, price)
    for i in range(1, 5):
        value = bar(START + i * P)
        if i == 1:
            value.close = float('nan')
        registry.writes.clear()
        actor.on_bar(value)
        actual = dict(engine.sweep_on_bar('5m', value.ts_event, float(value.close)))
        expected = dict(registry.writes)
        if i == 4:
            assert math.isnan(expected.pop('sweep_follow_through_5m'))
            assert math.isnan(actual.pop('sweep_follow_through_5m'))
        assert actual == expected


@pytest.mark.parametrize('field', [5, 6, 7, 8, 9, 10])
@pytest.mark.parametrize('length', [2, 4])
def test_rejects_malformed_sweep_checkpoint(field, length):
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    sweep = list(state[8])
    values = list(sweep[field])
    sweep[field] = (values + values)[:length]
    state[8] = tuple(sweep)
    with pytest.raises(ValueError):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


def test_checkpoint_mid_window():
    actor, registry, engine = pair()
    for offset, price in [(1, 95000), (2, 95010)]:
        trade(actor, registry, engine, START + offset, price)
    engine = pickle.loads(pickle.dumps(engine))
    trade(actor, registry, engine, START + 3, 95020)
    close(actor, registry, engine, START + P)


def test_host_snapshot_matches_python_constructor(monkeypatch, tmp_path):
    from backend_nautilus.backtest.engine_runner import _make_sweep_actor
    from backend_nautilus.indicators.orderflow import sweep_actor as source
    from backend_nautilus.indicators import native_engine_actor as host

    captured = []
    class CaptureSnapshot(SweepSnapshot):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)

    monkeypatch.setattr(source, 'SweepSnapshot', CaptureSnapshot)
    monkeypatch.setattr(host, 'SweepSnapshot', CaptureSnapshot)
    py_registry, native_registry = Registry(), Registry()
    monkeypatch.setenv('RTB_NATIVE_ENGINE', '')
    python_actor = _make_sweep_actor(py_registry, tmp_path)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'sweep')
    native_actor = _make_sweep_actor(native_registry, tmp_path)
    python_actor.publish_data = lambda *args: None
    native_actor.publish_data = lambda *args: None
    for offset, price in [(1, 95000), (2, 95010), (3, 95020), (251, 95020)]:
        value = tick(START + offset, price)
        value.size = 0.02
        value.aggressor_side = AggressorSide.BUYER
        python_actor.on_trade_tick(value)
        native_actor.on_trade_tick(value)
    value = bar(START + P, '5m')
    python_actor.on_bar(value)
    native_actor.on_bar(value)
    assert_writes_equal(native_registry.writes, py_registry.writes)
    assert len(captured) == 2
    assert captured[0] == captured[1]


@pytest.mark.parametrize('timestamp,price', [(0, 95000), (START + 1, float('nan'))])
def test_edge_trade_matches_python(timestamp, price):
    actor, registry, engine = pair()
    trade(actor, registry, engine, timestamp, price)
