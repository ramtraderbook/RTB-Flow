"""Source-hook contract over stock Subscription objects, not a publisher integration."""
import importlib.util
from pathlib import Path

import pytest
from nautilus_trader.common.component import MessageBus, Subscription, TestClock
from nautilus_trader.model.identifiers import TraderId

spec = importlib.util.spec_from_file_location('boundary_adapter', Path(__file__).with_name('publisher_boundary_adapter.py'))
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


def subscriptions(*handlers):
    bus = MessageBus(trader_id=TraderId('BRIDGE-001'), clock=TestClock())
    for i, handler in enumerate(handlers):
        bus.subscribe('trade', handler, priority=len(handlers) - i)
    records = tuple(bus.subscriptions())
    assert all(type(record) is Subscription for record in records)
    return bus, records


def test_original_handlers_and_unknown_interposed_registration():
    events = []
    def cvd(tick): events.append(('cvd', tick))
    def unknown(tick): events.append(('unknown', tick))
    def delta(tick): events.append(('delta', tick))
    bus, records = subscriptions(cvd, unknown, delta)
    msg = object()
    assert adapter.dispatch(records, msg) is None
    assert events == [('cvd', msg), ('unknown', msg), ('delta', msg)]
    assert adapter.cvd_delta_capability() == (False, adapter.MISSING_FRAMEWORK_CONTINUATION)
    assert bus is not None


def test_nested_frame_uses_its_own_captured_tuple():
    events = []
    inner = object()
    outer = object()
    def added(tick): events.append(('added', tick))
    def first(tick):
        events.append(('first', tick))
        if tick is outer:
            bus.subscribe('trade', added, priority=2)
            assert adapter.dispatch(tuple(bus.subscriptions()), inner) is None
    def last(tick): events.append(('last', tick))
    bus, records = subscriptions(first, last)
    assert adapter.dispatch(records, outer) is None
    assert events == [('first', outer), ('first', inner), ('last', inner),
                      ('added', inner), ('last', outer)]


def test_exception_identity_and_prefix_no_retry():
    events = []
    error = RuntimeError('real handler failure')
    def first(tick): events.append('first')
    def fail(tick):
        events.append('fail')
        raise error
    def last(tick): events.append('last')
    bus, records = subscriptions(first, fail, last)
    with pytest.raises(RuntimeError) as caught:
        adapter.dispatch(records, object())
    assert caught.value is error
    assert events == ['first', 'fail']
    assert bus is not None


def test_adjacent_real_framework_handlers_still_not_admitted():
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.registry.adapter import RegistryAdapter
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import InstrumentId, TradeId
    from nautilus_trader.model.objects import Price, Quantity

    class Engine:
        def key_table(self): return []
    engine = Engine()
    cvd = NativeEngineActor(RegistryAdapter(), slot='cvd', engine=engine)
    delta = NativeEngineActor(RegistryAdapter(), slot='delta', engine=engine)
    bus, records = subscriptions(cvd.handle_trade_tick, delta.handle_trade_tick)
    tick = TradeTick(InstrumentId.from_str('BTCUSDT-PERP.BINANCE'), Price.from_str('100.00'),
                     Quantity.from_str('1.000'), AggressorSide.BUYER, TradeId('1'), 1, 1)
    assert records[0].handler.__self__ is cvd
    assert records[1].handler.__self__ is delta
    assert cvd._engine is delta._engine
    assert adapter.cvd_delta_capability()[0] is False
    assert adapter.dispatch(records, tick) is None  # stopped actors retain framework handling
    assert bus is not None
