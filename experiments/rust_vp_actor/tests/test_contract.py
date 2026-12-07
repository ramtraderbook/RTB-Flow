"""Differential checks for the isolated fused kernel (not a Rust actor)."""
import random
import struct
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import enriched, _native  # noqa: E402
from backend_nautilus.indicators.general import volume_profile as vp  # noqa: E402


def exact(value):
    if type(value) is float:
        return ("float", struct.pack("!d", value))
    if isinstance(value, dict):
        return {key: exact(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return tuple(exact(item) for item in value)
    return value


def oracle(calc, price):
    result = calc.compute(include_profile=False)
    if not result:
        return {}, None, None, None, None
    levels = calc._sorted_levels()
    hvn, lvn = vp._find_nearest_nodes(calc._profile, price, levels)
    shape, bias = vp._classify_shape(calc._profile, result["vpoc"], levels)
    return result, hvn, lvn, shape, bias


def check(calc, price):
    actual = enriched(calc, price)
    assert exact(actual) == exact(oracle(calc, price))
    return exact(actual)


def test_empty_and_trade():
    calc = vp._VPCalculator("4h")
    assert enriched(calc, 100.0) == ({}, None, None, None, None)
    calc.add_trade(100.0, 2.0, False)
    assert check(calc, 100.0) == exact(({"vpoc": 100.0, "vah": 100.0,
        "val": 100.0, "total_volume": 2.0}, None, None, None, None))
    calc.on_bar_close()
    assert enriched(calc, 100.0) == ({}, None, None, None, None)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_rejected(value):
    calc = vp._VPCalculator("4h")
    calc.add_trade(100.0, 1.0, False)
    with pytest.raises(ValueError, match="finite"):
        enriched(calc, value)
    assert calc.compute(False)["total_volume"] == 1.0


def test_differential():
    calc = vp._VPCalculator("4h")
    for price, qty in [(100.0, 1.0), (120.0, 5.0), (140.0, 1.0)]:
        calc.add_trade(price, qty, False)
    check(calc, 111.0)


def test_reject_nonnative_values():
    np = pytest.importorskip("numpy")
    calc = vp._VPCalculator("4h")
    calc.add_trade(100.0, 1.0, False)
    for value in (np.float32(100), Decimal("100"), 100):
        with pytest.raises(TypeError):
            enriched(calc, value)
    for value in (np.float32(1), float("nan"), float("inf")):
        calc._profile[100.0]["vol"] = value
        with pytest.raises((TypeError, ValueError)):
            enriched(calc, 100.0)


def test_c2_extrema_and_nan_guard():
    for volumes in ((1.0, 1.0, 2.0), (2.0, 1.0, 1.0), (1.0, 2.0, 1.0), (1.0, 1.0, 1.0)):
        calc = vp._VPCalculator("4h")
        for i, volume in enumerate(volumes):
            calc.add_trade(70000.0 + 20.0 * i, volume, False)
        check(calc, 70030.0)
        calc._profile[70040.0]["vol"] = float("nan")
        with pytest.raises(ValueError, match="finite"):
            enriched(calc, 70030.0)


def test_randomized_determinism():
    def run():
        rng = random.Random(316279)
        calc = vp._VPCalculator("4h")
        results = []
        for i in range(20_000):
            price = 70000.0 + 10.0 * rng.randrange(20) + rng.choice((0.0, 0.1, 9.9))
            calc.add_trade(price, rng.choice((0.1, 0.2, 1.0, 2.0, 3.0)), bool(rng.randrange(2)))
            results.append(check(calc, price))
            if i % 100 == 99:
                calc.on_bar_close()
        return results
    assert run() == run()
