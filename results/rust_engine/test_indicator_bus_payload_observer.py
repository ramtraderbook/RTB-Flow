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
