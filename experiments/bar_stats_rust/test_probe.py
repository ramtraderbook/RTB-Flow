import pickle

from backend_nautilus.indicators.general.bar_stats import BarStatsCalculator as Reference


def test_boundary_oi_and_checkpoint():
    from barstats_probe_native import BarStatsCalculator

    reference, candidate = Reference(), BarStatsCalculator()
    trades = [
        {'timestamp': 1767311100000, 'price': 100.0, 'quantity': 0.125, 'is_buyer_maker': False},
        {'timestamp': 1767311100100, 'price': 101.0, 'quantity': 0.2, 'is_buyer_maker': True},
        {'timestamp': 1767311400000, 'price': 99.0, 'quantity': 1.23445, 'is_buyer_maker': False},
        {'timestamp': 1767311700000, 'price': 102.0, 'quantity': 0.03125, 'is_buyer_maker': True},
    ]
    for i, trade in enumerate(trades):
        if i in (0, 2):
            reference.update_oi(60000.0 + i)
            candidate.update_oi(60000.0 + i)
        assert candidate.update_trade(trade) == reference.update_trade(trade)
        for tf in ('5m', '15m', '1h', '4h', '1D', 'unknown'):
            assert candidate.get_history(tf) == reference.get_history(tf)
        if i == 2:
            candidate = pickle.loads(pickle.dumps(candidate, protocol=5))


def test_decimal_rounding_bits_match_cpython():
    import math
    import random
    import struct

    from barstats_probe_native import round_probe

    rng = random.Random(190714)
    binary = struct.Struct('!d')
    candidates = [0.0, -0.0, 0.125, 0.375, 0.03125, 0.09375, 2.675,
                  0.00005, 0.00015, math.ulp(0.0), 2**53 / 10000, 2**53 / 100]
    for _ in range(10_000):
        x = binary.unpack(rng.getrandbits(64).to_bytes(8, 'big'))[0]
        if math.isfinite(x):
            candidates.append(x)
    for n in (2, 4):
        for i in range(-500, 501):
            middle = (i + 0.5) / (10**n)
            candidates.extend((middle, math.nextafter(middle, -math.inf),
                               math.nextafter(middle, math.inf)))
        for x in candidates:
            assert binary.pack(round_probe(x, n)) == binary.pack(round(x, n)), (x, n)
