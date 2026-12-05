"""Bounded observations using the stock MessageBus and snapshot classes."""
import importlib.util
from pathlib import Path

import pytest
from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import DataType
from nautilus_trader.model.identifiers import TraderId
from backend_nautilus.indicators.orderflow.cvd_actor import CVDSnapshot
from backend_nautilus.indicators.orderflow.delta_actor import DeltaSnapshot


def observer_module():
    spec = importlib.util.spec_from_file_location('indicator_bus_payload_observer', Path(__file__).with_name('indicator_bus_payload_observer.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bus():
    return MessageBus(trader_id=TraderId('OBSERVER-001'), clock=TestClock())


def delta(value=1.0, event=10, init=11):
    return DeltaSnapshot('BTCUSDT-PERP.BINANCE', '5m', event, init, {'value': value})


def cvd(value=1.0, event=10, init=11):
    return CVDSnapshot('BTCUSDT-PERP.BINANCE', '5m', event, init, value, None, 2.0, 'up', None, 0, None, None, 0, None, [(1, value)])


def topic(cls):
    return 'data.' + DataType(cls, metadata={'tf': '5m'}).topic


def capture(items):
    b = bus()
    with observer_module().attach(b) as probe:
        for cls, factory in items:
            b.publish(topic(cls), factory())
        return probe.report()


def test_real_bus_constructor_timestamp_observation():
    b = bus()
    probe = observer_module().attach(b)
    obj = delta()
    b.publish(topic(DeltaSnapshot), obj)
    assert probe.report()['total'] == 1
    probe.close()


def test_stock_objects_and_immutable_delivery():
    b = bus()
    with observer_module().attach(b) as probe:
        d, c = delta(), cvd()
        for obj in (d, c):
            with pytest.raises(NotImplementedError):
                _ = obj.ts_event
            with pytest.raises(NotImplementedError):
                _ = obj.ts_init
            b.publish(topic(type(obj)), obj)
        before = probe.report()
        d.indicators['value'] = 999
        assert probe.report() == before
        assert before['total'] == 2
        assert before['public_timestamp_accessors'] == 'not demonstrated'
        assert [x[0] for x in before['events']] == [topic(DeltaSnapshot), topic(CVDSnapshot)]


def test_digest_discriminates_type_value_order_and_both_times_for_both_classes():
    base = [(DeltaSnapshot, delta), (CVDSnapshot, cvd)]
    reference = capture(base)
    assert capture(base) == reference
    variants = [
        [(CVDSnapshot, cvd), (DeltaSnapshot, delta)],
        [(CVDSnapshot, cvd), (CVDSnapshot, cvd)],
        [(DeltaSnapshot, lambda: delta(-0.0)), (CVDSnapshot, cvd)],
        [(DeltaSnapshot, lambda: delta(1)), (CVDSnapshot, cvd)],
        [(DeltaSnapshot, delta), (CVDSnapshot, lambda: cvd(-0.0))],
    ]
    for factory, cls in ((delta, DeltaSnapshot), (cvd, CVDSnapshot)):
        for kw in ({'event': 12}, {'init': 12}):
            items = [(DeltaSnapshot, delta), (CVDSnapshot, cvd)]
            items[0 if cls is DeltaSnapshot else 1] = (cls, lambda f=factory, k=kw: f(**k))
            variants.append(items)
    for variant in variants:
        assert capture(variant)['sha256'] != reference['sha256']


def test_constructor_kwargs_and_cleanup():
    import weakref
    b = bus()
    original = DeltaSnapshot.__new__
    with observer_module().attach(b) as probe:
        obj = DeltaSnapshot(instrument_id='BTCUSDT-PERP.BINANCE', timeframe='5m', ts_event=10, ts_init=11, indicators={'value': 1.0})
        ref = weakref.ref(obj)
        b.publish(topic(DeltaSnapshot), obj)
        del obj
        assert ref() is None
        assert not probe._captured
    assert DeltaSnapshot.__new__ is original


def test_expanded_stock_topics_order_and_cleanup():
    from backend_nautilus.indicators.general.ohlcv_actor import OHLCVSnapshot
    from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsSnapshot
    from backend_nautilus.indicators.general.vwap_actor import VWAPSnapshot
    from backend_nautilus.indicators.general.general_accumulators_actor import VolumeSnapshot, TradesSnapshot
    from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import AggTradeOrderFlowExtrasSnapshot
    classes = (OHLCVSnapshot, PriceLevelsSnapshot, VWAPSnapshot, VolumeSnapshot, TradesSnapshot, AggTradeOrderFlowExtrasSnapshot)
    originals = [cls.__new__ for cls in classes]
    b = bus()
    with observer_module().attach(b, expanded=True) as probe:
        objects = [OHLCVSnapshot('X', '5m', 10, 11, {'close': 1.0}),
                   PriceLevelsSnapshot('X', 10, 11, {'high': 2.0}, '5m'),
                   VWAPSnapshot('X', 10, 11, {'vwap': 3.0}),
                   VolumeSnapshot('X', '5m', 10, 11, {'volume': 4.0}),
                   TradesSnapshot('X', '5m', 10, 11, {'trades': 5}),
                   AggTradeOrderFlowExtrasSnapshot('X', 10, 11, {'vpin': 6.0}, 'vpin')]
        topics = [topic(OHLCVSnapshot), topic(PriceLevelsSnapshot),
                  'data.' + DataType(VWAPSnapshot).topic, topic(VolumeSnapshot), topic(TradesSnapshot),
                  'data.' + DataType(AggTradeOrderFlowExtrasSnapshot, metadata={'source': 'vpin'}).topic]
        for t, obj in zip(topics, objects):
            b.publish(t, obj)
        assert [event[0] for event in probe.report()['events']] == topics
        assert probe.report()['total'] == 6
        with pytest.raises(TypeError):
            b.publish(topic(OHLCVSnapshot), objects[1])
        objects[0].bar_dict['bad'] = object()
        with pytest.raises(TypeError):
            b.publish(topic(OHLCVSnapshot), objects[0])
        assert probe.report()['total'] == 6
    assert [cls.__new__ for cls in classes] == originals


def test_expanded_digests_and_constructor_failure_cleanup():
    from backend_nautilus.indicators.general.vwap_actor import VWAPSnapshot
    b = bus()
    t = 'data.' + DataType(VWAPSnapshot).topic
    original = VWAPSnapshot.__new__
    def run(events):
        with observer_module().attach(b, expanded=True) as probe:
            for event, init, value in events:
                b.publish(t, VWAPSnapshot('X', event, init, {'v': value}))
            return probe.report()['sha256']
    baseline = run([(10, 11, 1.0), (12, 13, 2.0)])
    for variant in ([(12, 13, 2.0), (10, 11, 1.0)],
                    [(9, 11, 1.0), (12, 13, 2.0)],
                    [(10, 9, 1.0), (12, 13, 2.0)],
                    [(10, 11, 1), (12, 13, 2.0)]):
        assert run(variant) != baseline
    with observer_module().attach(b, expanded=True) as probe:
        with pytest.raises((TypeError, OverflowError)):
            VWAPSnapshot('X', 1.5, 11, {})
        assert not probe._captured
    assert VWAPSnapshot.__new__ is original


def test_unobserved_and_unknown_values_fail_closed():
    unobserved = delta()
    b = bus()
    with observer_module().attach(b) as probe:
        with pytest.raises((ValueError, TypeError)):
            b.publish(topic(DeltaSnapshot), unobserved)
        obj = delta()
        obj.indicators['bad'] = object()
        with pytest.raises(TypeError):
            b.publish(topic(DeltaSnapshot), obj)
        assert probe.report()['total'] == 0
