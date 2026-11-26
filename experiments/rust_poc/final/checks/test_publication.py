"""Full-publication A vs C over multi-day/week synthetic stream + klines. Run isolated with fused .pyd on path."""
import random
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT / 'experiments/rust_poc/final/native')]
from backend_nautilus.indicators.general import volume_profile as vp  # noqa: E402


def exact(v):
    if isinstance(v, float):
        return ('f', struct.pack('!d', v))
    if isinstance(v, dict):
        return ('d', tuple((k, exact(x)) for k, x in v.items()))
    if isinstance(v, (list, tuple)):
        return (type(v).__name__, tuple(map(exact, v)))
    return (type(v).__name__, v)


def klines(n, step_ms, t0, rng):
    out = []
    p = 70000.0
    for i in range(n):
        p += rng.uniform(-80, 80)
        out.append({'timestamp': t0 + i * step_ms, 'open': p, 'high': p + 40, 'low': p - 40, 'close': p + rng.uniform(-30, 30), 'volume': rng.uniform(1, 900)})
    return out


def run(seed, ticks, publish_every):
    rng = random.Random(seed)
    calc = vp.VolumeProfileCalculator()
    calc.update_from_klines_1h(klines(720, 3_600_000, 1_770_000_000_000, rng))
    calc.update_from_klines_1d(klines(365, 86_400_000, 1_740_000_000_000, rng))
    out, price, ts = [], 70000.0, 1_772_000_000_000  # starts mid-week
    for i in range(ticks):
        ts += rng.choice([1, 50, 900, 20_000, 400_000])  # spans several 4h/1D/1W boundaries
        price = max(1000.0, price + rng.choice([-1, -0.1, 0, 0.1, 1, 10, -10]) * rng.randint(0, 5))
        side = rng.random() < 0.5
        out.append(('upd', exact(calc.update_trade({'timestamp': ts, 'price': price, 'quantity': rng.choice([0.001, 0.01, 0.5, 2.0]), 'is_buyer_maker': side}))))
        if i % publish_every == 0:
            r1 = calc.get_indicators()
            r2 = calc.get_indicators()  # repeat on same state: no aliasing/state drift
            out.append(('pub', exact(r1), exact(r2)))
    return out


class Publication(unittest.TestCase):
    def test_install_preserves_publications(self):
        for seed, ticks, every in ((1, 6000, 7), (2, 6000, 1), (3, 3000, 13)):
            base = run(seed, ticks, every)
            import fused_adapter
            orig = vp.VolumeProfileCalculator.get_indicators
            fused_adapter.install()
            try:
                cand = run(seed, ticks, every)
            finally:
                vp.VolumeProfileCalculator.get_indicators = orig
            self.assertEqual(len(base), len(cand))
            for i, (a, c) in enumerate(zip(base, cand)):
                self.assertEqual(a, c, f'seed={seed} event={i}')


if __name__ == '__main__':
    unittest.main()
