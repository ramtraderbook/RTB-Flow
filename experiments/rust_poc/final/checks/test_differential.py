"""Lightweight exact A/C differential; run with python -B -m unittest discover -s experiments/rust_poc/final/checks.

Use -S only if dependencies are made available independently; do not inject sitecustomize.
"""
import importlib.util
import random
import struct
import unittest
from pathlib import Path

from backend_nautilus.indicators.general import volume_profile as vp

ROOT = Path(__file__).resolve().parents[4]
ADAPTER = ROOT / 'experiments/rust_poc/final/native/fused_adapter.py'


def exact(value):
    if isinstance(value, float):
        return ('float', struct.pack('!d', value))
    if isinstance(value, dict):
        return ('dict', tuple((exact(k), exact(v)) for k, v in value.items()))
    if isinstance(value, (tuple, list)):
        return (type(value).__name__, tuple(map(exact, value)))
    return (type(value).__name__, value)


def oracle(calc, price):
    result = calc.compute(include_profile=False)
    if not result:
        return {}, None, None, None, None
    levels = calc._sorted_levels()
    h, l = vp._find_nearest_nodes(calc._profile, price, levels)
    shape, bias = vp._classify_shape(calc._profile, result['vpoc'], levels)
    return result, h, l, shape, bias


def cases():
    yield []
    for volumes in ([1], [1, 1], [1, 3, 1], [1, 3, 0, 1, 3, 1],
                    [0, 0], [1e16, 1, 1, 1e-12], [1, 1, 1],
                    [1e-12, 1e12, 1e-12]):
        yield [(70000 + i * 10, v, bool(i % 2)) for i, v in enumerate(volumes)]
    rng = random.Random(271828)
    for _ in range(100):
        yield [(70000 + rng.randrange(-50, 51) * 10,
                rng.choice([0., 1e-12, 0.1, 1., 1e12]), bool(rng.randrange(2)))
               for _ in range(rng.randrange(1, 100))]


def make(trades):
    c = vp._VPCalculator('test')
    for args in trades:
        c.add_trade(*args)
    return c


class OracleTests(unittest.TestCase):
    def test_exact_distinguishes_bits_and_order(self):
        self.assertNotEqual(exact(0.0), exact(-0.0))
        self.assertNotEqual(exact({'a': 1, 'b': 2}), exact({'b': 2, 'a': 1}))

    def test_seeded_oracle_and_reset(self):
        for trades in cases():
            c = make(trades)
            self.assertEqual(exact(oracle(c, 70000)), exact(oracle(c, 70000)))
            c.on_bar_close()
            self.assertEqual(oracle(c, 70000), ({}, None, None, None, None))


class CandidateTests(unittest.TestCase):
    def test_enriched_exact(self):
        spec = importlib.util.spec_from_file_location('isolated_fused_adapter', ADAPTER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for trades in cases():
            for price in (0., 70000., 70005., 90000.):
                a, c = make(trades), make(trades)
                self.assertEqual(exact(oracle(a, price)), exact(module.enriched(c, price)))
