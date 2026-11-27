"""Small public-interface differential; run with unittest discover in a C2-enabled environment."""
import importlib
import struct
import unittest

from backend_nautilus.indicators.general import volume_profile as vp


def exact(value):
    if type(value) is float:
        return (float, struct.pack('!d', value))
    if isinstance(value, dict):
        return (type(value), tuple((exact(k), exact(v)) for k, v in value.items()))
    if isinstance(value, (tuple, list)):
        return (type(value), tuple(map(exact, value)))
    return (type(value), value)


def stream():
    calc = vp.VolumeProfileCalculator()
    out = [exact(calc.get_indicators())]
    for i in range(40):
        trade = {'timestamp': 1772000000000 + i * 4000000,
                 'price': 70000.0 + (i % 5) * 10.0,
                 'quantity': (0.0, 1.0, 3.0)[i % 3],
                 'is_buyer_maker': bool(i % 2)}
        out.append(exact(calc.update_trade(trade)))
        out.append(exact(calc.get_indicators()))
        out.append(exact(calc.get_indicators()))
    return out


class Publication(unittest.TestCase):
    def test_period_transitions_and_repeated_publication(self):
        baseline = stream()
        adapter = importlib.import_module('experiments.rust_poc.hybrid.hybrid_adapter')
        original = vp.VolumeProfileCalculator.get_indicators
        adapter.COUNTS.clear()
        try:
            adapter.install()
            candidate = stream()
            self.assertEqual(baseline, candidate)
            self.assertGreater(adapter.COUNTS['RUST_FASTPATH'], 0)
        finally:
            vp.VolumeProfileCalculator.get_indicators = original
