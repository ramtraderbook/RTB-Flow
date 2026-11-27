"""Exact differential against the public publication path, including fallback state."""
import copy
import math
import unittest
from decimal import Decimal
from fractions import Fraction

import numpy as np
import hybrid_adapter as d
from backend_nautilus.indicators.general import volume_profile as vp
from test_publication import exact

class FloatChild(float): pass
class IntChild(int): pass

class Matrix(unittest.TestCase):
    def compare(self, mutate, expected):
        a = vp.VolumeProfileCalculator()
        for i, vol in enumerate((1., 3., 1., 3., 1.)):
            a._trade_calcs['4h'].add_trade(70000. + 10*i, vol, False)
        a._current_price = 70020.
        mutate(a)
        b = copy.deepcopy(a)
        original = vp.VolumeProfileCalculator.get_indicators
        def outcome(c):
            try: return ('return', exact(c.get_indicators()))
            except Exception as e: return ('raise', type(e), str(e))
        base = outcome(a)
        d.COUNTS.clear()
        try:
            d.install()
            result = outcome(b)
        finally:
            vp.VolumeProfileCalculator.get_indicators = original
        self.assertEqual(base, result)
        self.assertGreater(d.COUNTS[expected], 0)

    def test_type_matrix(self):
        for value in (np.float32(70020), np.float64(70020), FloatChild(70020), IntChild(70020), 70020, True, Decimal('70020'), Fraction(70020), float('nan'), float('inf'), -0., 5e-324):
            with self.subTest(value=repr(value), type=type(value)):
                self.compare(lambda c: setattr(c, '_current_price', value), 'PYTHON_FALLBACK')

    def test_quantities_and_mutation(self):
        for value in (np.float32(1), np.float64(1), FloatChild(1), IntChild(1), 1, True, Decimal('1'), Fraction(1), float('nan'), float('inf'), -0., 5e-324):
            with self.subTest(value=repr(value), type=type(value)):
                def mutate(c):
                    row = next(iter(c._trade_calcs['4h']._profile.values()))
                    row['vol'] = value
                self.compare(mutate, 'PYTHON_FALLBACK' if type(value) is not float or not math.isfinite(value) else 'RUST_FASTPATH')

    def test_cache_and_rebuild(self):
        def stale(c):
            x = c._trade_calcs['4h']; x._sorted_levels(); x._levels_cache.reverse()
        def malformed(c):
            x = c._trade_calcs['4h']; x._sorted_levels(); x._levels_cache[0] = ('bad', {})
        for mutation in (stale, malformed):
            with self.subTest(mutation=mutation.__name__): self.compare(mutation, 'PYTHON_FALLBACK')

    def test_finite_fastpath(self):
        self.compare(lambda c: None, 'RUST_FASTPATH')
