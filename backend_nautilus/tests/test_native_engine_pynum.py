"""Differential checks for the native CPython numeric helpers."""
import math
import random
import struct
import sys

import pytest

from backend_nautilus.native.engine_native import load_native


def same_float(actual, expected):
    if math.isnan(expected):
        return math.isnan(actual)
    return struct.pack('>d', actual) == struct.pack('>d', expected)


def test_stddev_differential():
    from backend_nautilus.indicators.general.bar_stats import _stddev

    native = load_native()
    rng = random.Random(20261206)

    def compare(values):
        try:
            expected = _stddev(values)
        except (OverflowError, ValueError) as error:
            with pytest.raises(type(error)):
                native.pynum_stddev(values)
        else:
            assert same_float(native.pynum_stddev(values), expected), values

    for values in ([], [1.0], [1.0, 1.0], [-5.0, -1.0], [1e-300, -1e-300],
                   [1e300, -1e300], [float('inf'), 1.0], [float('nan'), 1.0]):
        compare(values)
    scales = [1e-300, 1e-160, 1e-10, 1.0, 1e10, 1e150, 1e300]
    for i in range(1_000_000):
        n = 1 + i % 8
        scale = scales[i % len(scales)]
        values = [rng.uniform(-1.0, 1.0) * scale for _ in range(n)]
        if i % 17 == 0:
            values = [values[0]] * n
        compare(values)


def test_round_differential():
    native = load_native()
    rng = random.Random(20261203)
    special = [0.125, 2.675, 1.005, -0.125, -2.675, -1.005,
               0.0, -0.0, 5e-324, -5e-324, 1e308, -1e308,
               float('nan'), float('inf'), -float('inf')]
    for value in special:
        for digits in range(-4, 9):
            assert same_float(native.pynum_round(value, digits), round(value, digits))
    for _ in range(1_000_000):
        value = struct.unpack('>d', rng.getrandbits(64).to_bytes(8, 'big'))[0]
        digits = rng.randrange(-4, 9)
        assert same_float(native.pynum_round(value, digits), round(value, digits))


def test_sum_differential():
    native = load_native()
    rng = random.Random(20261204)
    cases = [[], [1e100, 1.0, -1e100], [float('inf'), -float('inf')],
             [-0.0], [1e308, 1e308, -1e308], [5e-324, -5e-324]]
    for values in cases:
        assert same_float(native.pynum_sum(values, 0.0), sum(values, 0.0))
    for _ in range(1_000_000):
        x = math.ldexp(rng.uniform(-1.0, 1.0), rng.randrange(-1022, 1024))
        y = math.ldexp(rng.uniform(-1.0, 1.0), rng.randrange(-1022, 1024))
        values = [x, y, -x, rng.uniform(-1.0, 1.0)]
        start = rng.uniform(-1.0, 1.0)
        assert same_float(native.pynum_sum(values, start), sum(values, start))


def test_round_special_boundaries():
    native = load_native()
    for value in (sys.float_info.max, -sys.float_info.max, 1e308, -1e308,
                  float('inf'), -float('inf'), float('nan'), 5e-324, -5e-324):
        for digits in (-309, -308, -307, -1, 0, 323, 324):
            try:
                expected = round(value, digits)
            except OverflowError:
                with pytest.raises(OverflowError):
                    native.pynum_round(value, digits)
            else:
                assert same_float(native.pynum_round(value, digits), expected)


def test_sum_start_and_nonfinite():
    native = load_native()
    starts = [0.0, -0.0, 1.0, -1.0, float('inf'), -float('inf'), float('nan')]
    cases = [[], [-0.0], [1.0], [float('inf')], [-float('inf')],
             [float('nan')], [1e308, 1e308, -1e308], [1.0, float('inf'), -float('inf')]]
    for start in starts:
        for values in cases:
            assert same_float(native.pynum_sum(values, start), sum(values, start))


def test_pow_exceptions_and_complex_error_type_only():
    native = load_native()
    for base, exponent in [(0.0, -1.0), (-0.0, -3.0), (1e308, 2.0)]:
        with pytest.raises((ZeroDivisionError, OverflowError)) as expected:
            base ** exponent
        with pytest.raises(type(expected.value)):
            native.pynum_pow(base, exponent)
    # This compares error types only: Python produces a complex value before
    # round raises, while the f64-only hook raises earlier.
    assert isinstance((-1.0) ** 0.5, complex)
    with pytest.raises(TypeError):
        round((-1.0) ** 0.5, 2)
    with pytest.raises(TypeError):
        native.pynum_pow(-1.0, 0.5)


def test_pow_differential():
    native = load_native()
    rng = random.Random(20261205)
    for x, y in [(-3.0, 2.0), (0.0, 0.0), (-0.0, 3.0), (float('nan'), 0.0),
                 (1.0, float('nan')), (float('inf'), -1.0),
                 (-float('inf'), 3.0), (5e-324, 0.5)]:
        assert same_float(native.pynum_pow(x, y), x ** y)
    for _ in range(1_000_000):
        x = rng.uniform(0.001, 200_000.0)
        y = (0.5, 2.0)[rng.randrange(2)]
        assert same_float(native.pynum_pow(x, y), x ** y)
