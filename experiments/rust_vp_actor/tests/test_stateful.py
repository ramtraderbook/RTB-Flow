"""Stage 2 trade calculator differential contract."""
import struct
import sys
import random
import hashlib
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import _native, Differential  # noqa: E402
from backend_nautilus.indicators.general import volume_profile as vp  # noqa: E402


def bits(value):
    if type(value) is float:
        return struct.pack('!d', value)
    if isinstance(value, dict):
        return {key: bits(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return type(value)(bits(item) for item in value)
    return value


def test_trade_seed_and_close():
    rust = _native.RustVPCalculator('4h')
    python = vp._VPCalculator('4h')
    klines = [{'high': 101.0, 'low': 99.0, 'close': 100.0, 'volume': 2.0}]
    for calc in (rust, python):
        calc.seed_from_klines(klines)
        calc.add_trade(110.0, 3.0, False)
        calc.add_trade(100.0, 1.0, True)
    assert bits(rust.compute()) == bits(python.compute())
    result = python.compute(False)
    levels = python._sorted_levels()
    nodes = vp._find_nearest_nodes(python._profile, 105.0, levels)
    shape = vp._classify_shape(python._profile, result['vpoc'], levels)
    assert bits(rust.publish(105.0)) == bits((result, *nodes, *shape))
    assert bits(rust.on_bar_close()) == bits(python.on_bar_close())
    assert bits(rust.compute()) == bits(python.compute())


def test_kline_rebuild():
    rust = _native.RustKlineVPCalculator('1M', 'kline_1h', 3)
    python = vp._KlineVPCalculator('1M', 'kline_1h', 3)
    klines = [{'high': p, 'low': p, 'close': p, 'volume': v} for p, v in [(100.0, 1.0), (110.0, 3.0), (120.0, 1.0)]]
    assert bits(rust.update_from_klines_1h(klines)) == bits(python.update_from_klines_1h(klines))
    assert bits(rust.nearest_nodes(109.0)) == bits(python.nearest_nodes(109.0))
    assert bits(rust.get_current()) == bits(python.get_current())


def test_tracker_shared_categories():
    rust = _native.RustNakedVPOCTracker()
    python = vp.NakedVPOCTracker()
    for tracker in (rust, python):
        tracker.add(100.0, '4h', '2026-01-01', 2.0)
        tracker.add(200.0, '1D', '2026-01-01', 3.0)
        tracker.add(300.0, '1W', '2026-01-01', 4.0)
    assert bits(rust.get_all_by_category()) == bits(python.get_all_by_category())
    assert bits(rust.get_nearest(101.0, 1767312000.0)) == bits(python.get_nearest(101.0, 1767312000.0))
    assert bits(rust.check_naked_vpoc_tap(100.0, 1000.0, vp._TapTracker())) == bits(python.check_naked_vpoc_tap(100.0, 1000.0, vp._TapTracker()))
    assert bits(rust.check_touched(100.0)) == bits(python.check_touched(100.0))
    assert bits(rust.get_all_flat()) == bits(python.get_all_flat())


def test_shared_tracker_with_two_calculators():
    d = Differential()
    for kind, timeframe, price in (('trade', '4h', 70000.0), ('trade2', '1D', 70100.0)):
        d.call(kind, 'add_trade', price, 1.0, False)
        closed = d.python[kind].compute(False)
        d.call('tracker', 'add', closed['vpoc'], timeframe, '2026-01-01', closed['total_volume'])
        d.call(kind, 'on_bar_close')
    d.call('tracker', 'check_touched', 70000.0)
    d.call('tracker', 'get_all_by_category')
    d.call('tracker', 'check_touched', 70100.0)
    d.call('tracker', 'get_all_flat')


def test_kline_boundaries():
    d = Differential()
    klines = [{'high': 70000.0 + i*10, 'low': 70000.0 + i*10,
               'close': 70000.0 + i*10, 'volume': 1.0} for i in range(13)]
    for sequence in ([], klines[:1], klines[:12], klines, []):
        d.call('kline', 'update_from_klines_1h', sequence)
        d.call('kline', 'get_current')
        d.call('kline', 'nearest_nodes', 70050.0)
    d.call('kline', 'update_from_klines_1d', klines)


def test_rejection_matrix_preserves_state():
    np = pytest.importorskip('numpy')
    rust = _native.RustVPCalculator('4h')
    rust.add_trade(100.0, 1.0, False)
    baseline = bits(rust.compute())
    for value in (np.float32(1), Decimal('1'), 1, float('nan'), float('inf'), -float('inf')):
        error = ValueError if isinstance(value, float) and not __import__('math').isfinite(value) else TypeError
        for action in (lambda: rust.add_trade(value, 1.0, False),
                       lambda: rust.add_trade(100.0, value, False),
                       lambda: rust.publish(value),
                       lambda: rust.seed_from_klines([{'high': 100.0, 'low': 100.0, 'close': 100.0, 'volume': value}])):
            with pytest.raises(error):
                action()
            assert bits(rust.compute()) == baseline
    kline = _native.RustKlineVPCalculator('1M', 'kline_1h', 2)
    kline.update_from_klines_1h([{'high': 100.0, 'low': 100.0, 'close': 100.0, 'volume': 1.0}])
    baseline = bits(kline.get_current())
    tracker = _native.RustNakedVPOCTracker()
    tracker.add(100.0, '4h', '2026-01-01', 1.0)
    before = bits(tracker.get_all_by_category())
    for value in (np.float32(1), Decimal('1'), 1, float('nan'), float('inf'), -float('inf')):
        error = ValueError if isinstance(value, float) and not __import__('math').isfinite(value) else TypeError
        for action in (lambda: kline.update_from_klines_1h([{'high': 100.0, 'low': 100.0, 'close': 100.0, 'volume': value}]),
                       lambda: kline.nearest_nodes(value)):
            with pytest.raises(error):
                action()
            assert bits(kline.get_current()) == baseline
        for action in (lambda: tracker.check_touched(value),
                       lambda: tracker.add(value, '4h', '2026-01-01', 1.0),
                       lambda: tracker.add(100.0, '4h', '2026-01-01', value)):
            with pytest.raises(error):
                action()
            assert bits(tracker.get_all_by_category()) == before


def test_domain_exception_differential():
    d = Differential()
    d.call('tracker', 'add', 100.0, '4h', '2026-01-01', 1.0)
    d.call('tracker', 'get_nearest', 100.0, 0.0)
    d.call('tracker', 'get_nearest', 100.0, None)


def test_mixed_differential_determinism():
    def run():
        rng = random.Random(316279)
        d = Differential()
        digest = hashlib.sha256()
        for i in range(100_000):
            which = rng.choice(('trade', 'trade2'))
            op = rng.randrange(10)
            price = 70000.0 + rng.randrange(20) * 10.0
            if op < 3:
                result = d.call(which, 'add_trade', price, rng.choice((0.1, 1.0, 2.0)), bool(rng.randrange(2)))
            elif op == 3:
                result = d.call(which, 'publish', price)
            elif op == 4:
                result = d.call(which, 'on_bar_close')
            elif op == 5:
                k = [{'high': price, 'low': price, 'close': price, 'volume': 1.0}]
                result = d.call(which, 'seed_from_klines', k)
            elif op == 6:
                k = [{'high': price, 'low': price, 'close': price, 'volume': 1.0}]
                result = d.call('kline', 'update_from_klines_1h', k)
            elif op == 7:
                result = d.call('kline', 'nearest_nodes', price)
            elif op == 8:
                result = d.call('tracker', 'add', price, '4h' if which == 'trade' else '1D', '2026-01-01', 1.0)
            else:
                result = d.call('tracker', 'check_touched', price)
            digest.update(repr(result).encode())
        return digest.digest()
    assert run() == run()
