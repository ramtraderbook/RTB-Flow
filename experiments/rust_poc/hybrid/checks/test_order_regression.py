"""Known failing differential: public helper boundary can change the live profile."""
import unittest
from unittest.mock import patch
from backend_nautilus.indicators.general import volume_profile as vp
from experiments.rust_poc.hybrid import hybrid_adapter as d


def shape():
    obj = vp.VolumeProfileCalculator()
    calc = obj._trade_calcs['4h']
    for i, qty in enumerate((1., 1., 9., 1., 1.)):
        calc.add_trade(100.+10*i, qty, False)
    obj._current_price, obj._current_ts_ms = 111., 1772000000000
    original = obj._position
    def position(price, level):
        calc._profile[120.]['vol'] = 1.
        return original(price, level)
    with patch.object(obj, '_position', position):
        return obj.get_indicators()['profile_shape_4h']


class OrderRegression(unittest.TestCase):
    def test_shape_observes_same_row(self):
        before = shape()
        self.assertIsNone(before)
        with patch.object(vp.VolumeProfileCalculator,'get_indicators',vp.VolumeProfileCalculator.get_indicators):
            d.install()
            self.assertEqual(shape(),before)
