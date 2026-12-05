"""Synthetic publisher-owned dispatch model, NOT Nautilus or a speed measurement.

Nautilus 1.231.0 component.pyx invokes add_listener listeners after subscription
handlers, and provides no subscribe notification. A listener cannot own or replace
its resolved recipient walk. Integration requires an upstream public publisher API
that captures and walks each publication's resolved sequence, including nested
publications and exception propagation; this is neither a patch nor eligibility.
"""
import pytest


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
