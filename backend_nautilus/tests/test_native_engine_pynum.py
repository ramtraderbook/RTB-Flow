"""Differential checks for the native CPython numeric helpers."""
import math
import random
import struct

from backend_nautilus.native.engine_native import load_native


def same_float(actual, expected):
    if math.isnan(expected):
        return math.isnan(actual)
    return struct.pack('>d', actual) == struct.pack('>d', expected)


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


def test_pow_differential():
    native = load_native()
    rng = random.Random(20261205)
    for x, y in [(0.0, 0.0), (-0.0, 3.0), (float('nan'), 0.0),
                 (1.0, float('nan')), (float('inf'), -1.0),
                 (-float('inf'), 3.0), (5e-324, 0.5)]:
        assert same_float(native.pynum_pow(x, y), x ** y)
    for _ in range(1_000_000):
        x = rng.uniform(0.001, 200_000.0)
        y = (0.5, 2.0)[rng.randrange(2)]
        assert same_float(native.pynum_pow(x, y), x ** y)
