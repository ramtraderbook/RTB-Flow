"""Type-strict, bit-exact comparison of ordered registry writes."""
import struct


def _normalize(value):
    kind = type(value).__name__
    if isinstance(value, float):
        return kind, struct.pack('>d', value)
    if isinstance(value, dict):
        return kind, [(_normalize(k), _normalize(v)) for k, v in value.items()]
    if isinstance(value, (list, tuple)):
        return kind, [_normalize(item) for item in value]
    return kind, value


def assert_writes_equal(actual, expected):
    assert _normalize(actual) == _normalize(expected)
