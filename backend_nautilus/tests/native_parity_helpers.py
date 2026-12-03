"""Type-strict, NaN-stable comparison of ordered registry writes."""
import math


def _normalize(value):
    kind = type(value).__name__
    if isinstance(value, float):
        if math.isnan(value):
            return kind, 'NaN'
        if value == 0.0:
            return kind, value, math.copysign(1.0, value)
    if isinstance(value, dict):
        return kind, [(_normalize(k), _normalize(v)) for k, v in value.items()]
    if isinstance(value, (list, tuple)):
        return kind, [_normalize(item) for item in value]
    return kind, value


def assert_writes_equal(actual, expected):
    assert _normalize(actual) == _normalize(expected)
