"""Synthetic publisher-owned dispatch model, NOT Nautilus or a speed measurement.

Nautilus 1.231.0 component.pyx invokes add_listener listeners after subscription
handlers, and provides no subscribe notification. A listener cannot own or replace
its resolved recipient walk. Integration requires an upstream public publisher API
that captures and walks each publication's resolved sequence, including nested
publications and exception propagation; this is neither a patch nor eligibility.
"""
import pytest

from results.rust_engine.dispatch_probe.test_pair import IndicatorEngine


class Publisher:
    def __init__(self, fused):
        self.fused = fused
        self.handlers = []
        self.supported = ()
        self.pairs = 0

    def pair(self, first, second, event):
        # Simulation only: two Python calls, not the native experimental engine.
        self.pairs += 1
        first(event)
        second(event)

    def publish(self, event):
        recipients = tuple(self.handlers)
        if not self.fused:
            for handler in recipients:
                handler(event)
            return
        i = 0
        while i < len(recipients):
            if (i + 1 < len(recipients) and len(self.supported) == 2
                    and recipients[i] is self.supported[0]
                    and recipients[i + 1] is self.supported[1]):
                self.pair(recipients[i], recipients[i + 1], event)
                i += 2
            else:
                recipients[i](event)
                i += 1


def exercise(fused, layout, mutate=False, fail=None):
    p = Publisher(fused)
    effects = []
    def make(name):
        def handler(event):
            effects.append((event, name))
            if event == 'outer' and name == 'C' and mutate:
                p.handlers[:] = [handlers['C'], handlers['observer'], handlers['D']]
                p.publish('nested')
            if (event, name) == fail:
                raise ValueError('observer failure')
        return handler
    handlers = {name: make(name) for name in ('C', 'D', 'observer', 'unknown')}
    p.handlers[:] = [handlers[name] for name in layout]
    p.supported = (handlers['C'], handlers['D'])
    try:
        p.publish('outer')
        result = ('returned',)
    except ValueError as exc:
        result = (type(exc).__name__, str(exc))
    return effects, result, p.pairs


def exercise_native(fused, scenario):
    from nautilus_trader.model.enums import AggressorSide
    from backend_nautilus.indicators.native_engine_actor import _calendar_day_ms

    engine = IndicatorEngine()
    publisher = Publisher(fused)
    trace = []
    active = {'nested': False}
    paired_events = []

    def checkpoint(label):
        trace.append((label, engine.__getstate__()))

    class Tick:
        def __init__(self, name, timestamp):
            self.name, self.timestamp = name, timestamp
            self.calls = 0

        @property
        def trade_id(self):
            self.calls += 1
            trace.append((self.name, 'id', self.calls))
            if scenario == 'error' and self.name == 'outer' and self.calls == 2:
                raise ValueError('second')
            return 'real'

        @property
        def ts_event(self): return self.timestamp
        @property
        def price(self): return 68000.0
        @property
        def size(self): return 2.0
        @property
        def aggressor_side(self): return AggressorSide.BUYER

    def extract(tick, slot):
        trace.append((tick.name, 'extract', slot))
        checkpoint((tick.name, 'before', slot))
        if scenario == 'nested' and tick.name == 'outer' and slot == 'delta' and not active['nested']:
            active['nested'] = True
            publisher.handlers[:] = [handlers['C'], handlers['observer'], handlers['D']]
            publisher.publish(Tick('nested', 2_000_000_000))
            checkpoint(('outer', 'after_nested'))
        if str(tick.trade_id).startswith('NATIVE-CLOSE-'):
            return None
        return (_calendar_day_ms(tick.ts_event), float(tick.price), float(tick.size),
                tick.aggressor_side == AggressorSide.SELLER)

    def deliver(slot, effects):
        trace.extend((slot, key, value) for key, value in effects)

    def handler(slot):
        def receive(tick):
            args = extract(tick, slot)
            if args is not None:
                effects = getattr(engine, slot + '_on_trade')(*args)
                if slot == 'delta' and effects:
                    deliver(slot, effects)
            if slot == 'delta':
                checkpoint((tick.name, 'after', slot))
        return receive

    def observer(tick):
        trace.append((tick.name, 'observer'))
        checkpoint((tick.name, 'observer'))

    handlers = {'C': handler('cvd'), 'D': handler('delta'), 'observer': observer}
    publisher.supported = (handlers['C'], handlers['D'])
    publisher.handlers[:] = ([handlers['C'], handlers['observer'], handlers['D']]
                             if scenario == 'interposed' else
                             [handlers['C'], handlers['D'], handlers['observer']])

    def pair(first, second, tick):
        publisher.pairs += 1
        paired_events.append(tick.name)
        engine.experimental_ordered_trade_dispatch(
            ['cvd', 'delta'], 0, 0, 0.0, 0.0, False, tick, extract, deliver, lambda _: None)
        checkpoint((tick.name, 'after', 'delta'))
    publisher.pair = pair

    try:
        publisher.publish(Tick('outer', 1_000_000_000))
        outcome = ('returned',)
    except ValueError as error:
        outcome = (type(error).__name__, str(error))
    checkpoint('after_outer')
    publisher.publish(Tick('recovery', 3_000_000_000))
    checkpoint('after_recovery')
    return trace, outcome, paired_events


@pytest.mark.parametrize('scenario', ['nested', 'interposed', 'error'])
def test_native_publication_owned_scenarios(scenario):
    reference = exercise_native(False, scenario)
    candidate = exercise_native(True, scenario)
    assert reference[:2] == candidate[:2]
    assert reference[2] == []
    assert candidate[2] == ([] if scenario == 'interposed' else
                            (['outer'] if scenario == 'nested' else ['outer', 'recovery']))
    assert candidate[1] == (('ValueError', 'second') if scenario == 'error' else ('returned',))
    if scenario == 'nested':
        assert ('nested', 'observer') in candidate[0]
        assert candidate[0].index(('nested', 'observer')) < candidate[0].index(('outer', 'id', 2))
    if scenario == 'error':
        assert ('recovery', 'extract', 'delta') in candidate[0]


def test_nested_replacement_same_count_independently_resolves():
    baseline = exercise(False, ['C', 'D', 'unknown'], mutate=True)
    candidate = exercise(True, ['C', 'D', 'unknown'], mutate=True)
    assert baseline[:2] == candidate[:2] == ([('outer', 'C'), ('nested', 'C'),
        ('nested', 'observer'), ('nested', 'D'), ('outer', 'D'), ('outer', 'unknown')], ('returned',))
    assert candidate[2] == 1


@pytest.mark.parametrize('layout, pairs', [(['C', 'D', 'observer'], 1),
    (['C', 'observer', 'D'], 0), (['C', 'unknown', 'D'], 0),
    (['D', 'C'], 0), (['C', 'D', 'C', 'D'], 2)])
def test_only_adjacent_supported_positions(layout, pairs):
    reference = exercise(False, layout)
    actual = exercise(True, layout)
    assert actual[:2] == reference[:2] == ([("outer", x) for x in layout], ('returned',))
    assert actual[2] == pairs


@pytest.mark.parametrize('layout,fail,expected,pairs', [
    (['C', 'D', 'observer'], ('outer', 'C'), [('outer', 'C')], 1),
    (['C', 'D', 'observer'], ('outer', 'D'), [('outer', 'C'), ('outer', 'D')], 1),
    (['observer', 'C', 'D'], ('outer', 'observer'), [('outer', 'observer')], 0),
    (['C', 'observer', 'D'], ('outer', 'observer'), [('outer', 'C'), ('outer', 'observer')], 0)])
def test_exception_prefix(layout, fail, expected, pairs):
    reference = exercise(False, layout, fail=fail)
    actual = exercise(True, layout, fail=fail)
    assert actual[:2] == reference[:2] == (expected, ('ValueError', 'observer failure'))
    assert actual[2] == pairs
