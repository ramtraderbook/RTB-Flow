"""Bit-level differential checks against the interpreter's math module."""
import math
import random
import struct
import sys

import pytest
from backend_nautilus.native.engine_native import load_native


def outcome(fn, args):
    try:
        return ('value', struct.pack('<d', fn(*args)))
    except Exception as error:
        return ('error', type(error))


def test_lgamma_intermediates():
    num = [23531376880.410759688572007674451636754734846804940,
           42919803642.649098768957899047001988850926355848959,
           35711959237.355668049440185451547166705960488635843,
           17921034426.037209699919755754458931112671403265390,
           6039542586.3520280050642916443072979210699388420708,
           1439720407.3117216736632230727949123939715485786772,
           248874557.86205415651146038641322942321632125127801,
           31426415.585400194380614231628318205362874684987640,
           2876370.6289353724412254090516208496135991145378768,
           186056.26539522349504029498971604569928220784236328,
           8071.6720023658162106380029022722506138218516325024,
           210.82427775157934587250973392071336271166969580291,
           2.5066282746310002701649081771338373386264310793408]
    den = [0.0, 39916800.0, 120543840.0, 150917976.0, 105258076.0,
           45995730.0, 13339535.0, 2637558.0, 357423.0, 32670.0, 1925.0, 66.0, 1.0]
    x = 1331.5
    a = b = 0.0
    for n, d in zip(num, den):
        a = a / x + n
        b = b / x + d
    s = a / b
    expected = (s, math.log(s), math.log(x + 6.024680040776729583740234375 - 0.5))
    actual = load_native()._pynum_lgamma_parts(x)
    assert tuple(map(float.hex, actual)) == tuple(map(float.hex, expected)), (actual, expected)
    assert outcome(load_native()._pynum_log, (s,)) == outcome(math.log, (s,))


def test_pynum_math_differential():
    native = load_native()
    mismatches = []
    count = 0
    def compare(fn, oracle, args):
        nonlocal count
        count += 1
        expected, actual = outcome(oracle, args), outcome(fn, args)
        if actual != expected:
            mismatches.append((oracle.__name__, args, actual, expected))
    pairs = [(native._pynum_lgamma, math.lgamma), (native._pynum_exp, math.exp),
             (native._pynum_log, math.log), (native._pynum_log1p, math.log1p)]
    edges = [0.0, -0.0, 0.5, 1.0, 2.0, -0.5, -1.0, -2.0, 5e-324,
             -5e-324, 1e-21, -1e-21, 1e-20, -1e-20, sys.float_info.max,
             -sys.float_info.max, math.inf, -math.inf, math.nan]
    for native_fn, oracle in pairs:
        for x in edges:
            compare(native_fn, oracle, (x,))
    for n in range(2, 20001):
        nu = n / 2.0
        for x in (nu / 2.0, (nu + 1.0) / 2.0):
            compare(native._pynum_lgamma, math.lgamma, (x,))
    rng = random.Random(20261206)
    for i in range(200_000):
        x = struct.unpack('<d', rng.getrandbits(64).to_bytes(8, 'little'))[0] if i % 2 else rng.uniform(-750.0, 750.0)
        for native_fn, oracle in pairs:
            compare(native_fn, oracle, (x,))
        y = rng.uniform(-20.0, 20.0)
        compare(native._pynum_math_pow, math.pow, (x, y))
    for x in edges:
        for y in edges:
            compare(native._pynum_math_pow, math.pow, (x, y))
    assert not mismatches, f'{len(mismatches)} mismatches in {count} comparisons; first: {mismatches[:10]}'
