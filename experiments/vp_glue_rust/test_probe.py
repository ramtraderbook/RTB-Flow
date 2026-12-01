import math
import random
import struct


def test_round2_bits_match_cpython():
    from vp_glue_native import _native

    rng = random.Random(4)
    pack = struct.Struct("!d").pack
    values = [0.0, -0.0, 0.125, 0.375, 2.675, 95_000.005, 1e15 + 0.005]
    values += [x for x in (struct.unpack("!d", rng.getrandbits(64).to_bytes(8, "big"))[0] for _ in range(20_000))
               if math.isfinite(x)]
    for i in range(-2000, 2001):
        m = (i + 0.5) / 100
        values += [m, math.nextafter(m, -math.inf), math.nextafter(m, math.inf)]
    for x in values:
        assert pack(_native.round_probe(x)) == pack(round(x, 2)), x


def test_oracle_stream_exact():
    import oracle

    assert oracle.main.__module__ == "oracle"
    from vp_glue_native import NativeVolumeProfileCalculator as Native
    from backend_nautilus.indicators.general.volume_profile import VolumeProfileCalculator as Ref

    strip = lambda r: {k: v for k, v in r.items() if k != "wall_s"}
    ref = strip(oracle.run(Ref, 6_000, False))
    assert ref["taps"] > 0
    assert strip(oracle.run(Native, 6_000, False)) == ref
    assert strip(oracle.run(Native, 6_000, True)) == ref


def test_irregular_inputs_fall_back():
    from vp_glue_native import NativeVolumeProfileCalculator as Native
    from backend_nautilus.indicators.general.volume_profile import VolumeProfileCalculator as Ref

    for price in (95_000, float("nan"), 0.0):
        outs = []
        for cls in (Ref, Native):
            calc = cls()
            calc.update_trade({"timestamp": 1767312000000, "price": 95_000.0, "quantity": 1.0, "is_buyer_maker": False})
            calc._current_price = price
            try:
                outs.append(repr(calc.get_indicators()))
            except Exception as error:  # same exception in both lanes is parity too
                outs.append(f"{type(error).__name__}: {error}")
        assert outs[0] == outs[1], price
