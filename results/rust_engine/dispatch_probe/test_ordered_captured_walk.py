"""Differential model only; stock bus supplies the captured Subscription objects."""
import importlib.util
from pathlib import Path

import pytest
from nautilus_trader.common.component import MessageBus, Subscription, TestClock
from nautilus_trader.model.identifiers import TraderId

spec = importlib.util.spec_from_file_location('ordered_captured_walk', Path(__file__).with_name('ordered_captured_walk.py'))
walk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(walk)


def bus_with(*handlers):
    bus = MessageBus(trader_id=TraderId('WALK-001'), clock=TestClock())
    for i, handler in enumerate(handlers):
        bus.subscribe('trade', handler, priority=len(handlers) - i)
    records = tuple(bus.subscriptions())
    assert all(type(r) is Subscription for r in records)
    return bus, records


def test_original_and_admitted_differential():
    events = []
    def before(x): events.append(('before', x))
    def target(x): events.append(('target', x))
    def middle(x): events.append(('middle', x))
    def other(x): events.append(('other', x))
    def after(x): events.append(('after', x))
    bus, records = bus_with(before, target, middle, other, after)
    msg = object()
    bus.publish('trade', msg)
    baseline = events[:]
    events.clear()
    walk.dispatch(records, msg)
    assert events == baseline
    events.clear()
    def continuation(handler, value):
        handler(value)
        return walk.CALLED
    cap = walk.Capability('one', records[1].handler, continuation)
    walk.dispatch(records, msg, (cap,))
    assert events == baseline


def test_stock_and_model_read_reinitialized_record_handler_at_invocation():
    def run(mode):
        events = []
        def replacement(value): events.append('replacement')
        def first(value):
            events.append('first')
            later.__init__('trade', replacement, 1)
            assert later.handler is replacement
        def original(value): events.append('original')
        bus, records = bus_with(first, original)
        assert len(records) == 2
        assert records[0].handler is first and records[1].handler is original
        later = records[1]
        def stale_capability(handler, value):
            events.append('stale capability')
            return walk.NO_CALLBACK
        capability = walk.Capability('original', original, stale_capability)
        assert capability.handler is original
        if mode == 'stock':
            bus.publish('trade', object())
        elif mode == 'model':
            walk.dispatch(records, object(), (capability,))
        else:
            # Negative control: prebinding handlers and capability decisions is stale.
            bound = tuple((record.handler, capability if record.handler is capability.handler else None)
                          for record in records)
            for handler, cap in bound:
                if cap is None:
                    handler(None)
                else:
                    cap.continuation(handler, None)
        assert records[1] is later
        return events

    assert run('stock') == ['first', 'replacement']
    assert run('model') == ['first', 'replacement']
    assert run('eager-mutant') == ['first', 'stale capability']


def test_nested_snapshot_add_remove():
    def run(model):
        events = []
        outer, inner = object(), object()
        def added(x): events.append(('added', x is outer))
        def first(x):
            events.append(('first', x is outer))
            if x is outer:
                bus.unsubscribe('trade', last)
                bus.subscribe('trade', added, priority=0)
                if model:
                    walk.dispatch(tuple(bus.subscriptions()), inner)
                else:
                    bus.publish('trade', inner)
        def last(x): events.append(('last', x is outer))
        bus, records = bus_with(first, last)
        if model:
            walk.dispatch(records, outer)
        else:
            bus.publish('trade', outer)
        return events
    assert run(True) == run(False) == [('first', True), ('first', False), ('added', False), ('last', True)]


def test_identity_availability_and_consumed():
    events = []
    class Equal:
        def __eq__(self, other): return True
        def __call__(self, x): events.append(self)
    a, impostor = Equal(), Equal()
    bus, records = bus_with(a)
    exact = records[0].handler
    cap = walk.Capability('id', impostor, lambda h, x: pytest.fail('impostor admitted'))
    walk.dispatch(records, None, (cap,))
    assert len(events) == 1 and events[0] is a
    events.clear()
    cap = walk.Capability('id', exact, lambda h, x: walk.UNAVAILABLE)
    walk.dispatch(records, None, (cap,))
    assert len(events) == 1 and events[0] is a
    events.clear()
    walk.dispatch(records, None, (walk.Capability('id', exact, lambda h, x: walk.NO_CALLBACK),))
    assert events == []
    with pytest.raises(ValueError):
        walk.dispatch(records, None, (cap, walk.Capability('id', impostor, lambda h, x: walk.CALLED)))


def test_failure_prefix_exception_identity_and_invalid_status():
    events = []
    def first(x): events.append('first')
    def target(x): events.append('original')
    def last(x): events.append('last')
    bus, records = bus_with(first, target, last)
    error = RuntimeError('same')
    def fail(h, x):
        events.append('effect')
        raise error
    with pytest.raises(RuntimeError) as caught:
        walk.dispatch(records, None, (walk.Capability('x', records[1].handler, fail),))
    assert caught.value is error and events == ['first', 'effect']
    events.clear()
    def invalid(h, x):
        events.append('effect')
        return False
    with pytest.raises(ValueError):
        walk.dispatch(records, None, (walk.Capability('x', records[1].handler, invalid),))
    assert events == ['first', 'effect']


def test_duplicate_handler_rejected_before_any_effect_without_equality():
    events = []
    class Handler:
        def __eq__(self, other):
            pytest.fail('handler equality must not run')
        def __call__(self, value): events.append('target')
    handler = Handler()
    def before(value): events.append('before')
    bus, records = bus_with(before, handler)
    original = records[1].handler
    caps = (walk.Capability('a', original, lambda h, x: walk.UNAVAILABLE),
            walk.Capability('b', original, lambda h, x: walk.NO_CALLBACK))
    with pytest.raises(ValueError, match='duplicate handler'):
        walk.dispatch(records, object(), caps)
    assert events == []
    bus.publish('trade', object())
    assert events == ['before', 'target']


def test_capability_is_exact_and_frozen_across_outer_walk():
    events = []
    def before(value):
        events.append('before')
        with pytest.raises(AttributeError):
            cap.continuation = lambda h, x: walk.NO_CALLBACK
    def target(value): events.append('target')
    bus, records = bus_with(before, target)
    cap = walk.Capability('a', records[1].handler, lambda h, x: walk.UNAVAILABLE)
    with pytest.raises(AttributeError):
        cap.handler = before
    walk.dispatch(records, object(), (cap,))
    assert events == ['before', 'target']
    class SubCapability(walk.Capability): pass
    with pytest.raises(TypeError):
        walk.dispatch(records, object(), (SubCapability('b', target, lambda h, x: walk.UNAVAILABLE),))


def test_stock_error_prefix_matches_fallback_and_called_shim():
    events = []
    error = RuntimeError('same original failure')
    def before(value): events.append('before')
    def failing(value):
        events.append('failing')
        raise error
    def after(value): events.append('after')
    bus, records = bus_with(before, failing, after)
    message = object()
    for mode in ('stock', 'fallback', 'shim'):
        events.clear()
        with pytest.raises(RuntimeError) as caught:
            if mode == 'stock':
                bus.publish('trade', message)
            elif mode == 'fallback':
                walk.dispatch(records, message)
            else:
                def shim(handler, value):
                    handler(value)  # model only; not a native ABI
                    return walk.CALLED
                walk.dispatch(records, message, (walk.Capability('called', records[1].handler, shim),))
        assert caught.value is error
        assert events == ['before', 'failing']


def test_genuine_actor_handler_identity_with_real_trade_tick():
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.registry.adapter import RegistryAdapter
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import InstrumentId, TradeId
    from nautilus_trader.model.objects import Price, Quantity
    class Engine:
        def key_table(self): return []
    actor = NativeEngineActor(RegistryAdapter(), slot='cvd', engine=Engine())
    bus, records = bus_with(actor.handle_trade_tick)
    original = records[0].handler
    assert original.__self__ is actor
    tick = TradeTick(InstrumentId.from_str('BTCUSDT-PERP.BINANCE'), Price.from_str('100.00'),
                     Quantity.from_str('1.000'), AggressorSide.BUYER, TradeId('1'), 1, 1)
    seen = []
    def shim(handler, value):
        seen.append((handler, value))
        handler(value)
        return walk.CALLED
    bus.publish('trade', tick)
    walk.dispatch(records, tick, (walk.Capability('actor', original, shim),))
    assert seen[0][0] is original and seen[0][1] is tick


def test_two_recipients_independent_availability():
    events = []
    def first(x): events.append('first')
    def second(x): events.append('second')
    bus, records = bus_with(first, second)
    def available(h, x):
        h(x)
        return walk.CALLED
    caps = (walk.Capability('a', records[0].handler, lambda h, x: walk.UNAVAILABLE),
            walk.Capability('b', records[1].handler, available))
    walk.dispatch(records, None, caps)
    assert events == ['first', 'second']
