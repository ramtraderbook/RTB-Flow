"""Permanent fail-closed native VP and Python-oracle parity checks."""
import importlib
import inspect
import textwrap
import random
import struct

import pytest


def bits(value):
    if type(value) is float:
        return ('float', struct.pack('!d', value))
    if isinstance(value, dict):
        return {key: bits(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return (type(value).__name__, tuple(bits(item) for item in value))
    return value


def test_native_classes_and_randomized_parity():
    vp = importlib.import_module('backend_nautilus.indicators.general.volume_profile')
    rust = vp._VPCalculator('4h')
    python = vp.PyVPCalculator('4h')
    assert type(rust) is not type(python)
    rng = random.Random(316279)
    for i in range(3000):
        price = 70000.0 + rng.randrange(25)*10.0
        qty = rng.choice((0.1, 0.2, 1.0, 2.0))
        maker = bool(rng.randrange(2))
        rust.add_trade(price, qty, maker)
        python.add_trade(price, qty, maker)
        if i % 31 == 0:
            expected = python.compute(False)
            if expected:
                levels = python._sorted_levels()
                expected = (expected, *vp._find_nearest_nodes(python._profile, price, levels),
                            *vp._classify_shape(python._profile, expected['vpoc'], levels))
            else:
                expected = ({}, None, None, None, None)
            assert bits(rust.publish(price)) == bits(expected)
        if i % 97 == 96:
            assert bits(rust.on_bar_close()) == bits(python.on_bar_close())


def test_mixed_kline_and_tracker_parity():
    vp = importlib.import_module('backend_nautilus.indicators.general.volume_profile')
    native_k = vp._KlineVPCalculator('1M', 'kline_1h', 12)
    python_k = vp.PyKlineVPCalculator('1M', 'kline_1h', 12)
    native_t = vp.NakedVPOCTracker()
    python_t = vp.PyNakedVPOCTracker()
    rng = random.Random(384731)
    for i in range(3000):
        price = 70000.0 + rng.randrange(25) * 10.0
        operation = rng.randrange(4)
        if operation == 0:
            bars = [{'high': price + j*10.0, 'low': price + j*10.0,
                     'close': price + j*10.0, 'volume': float(1+rng.randrange(5))}
                    for j in range(rng.randrange(1, 15))]
            assert bits(native_k.update_from_klines_1h(bars)) == bits(python_k.update_from_klines_1h(bars))
        elif operation == 1:
            current = python_k.get_current()
            nodes = python_k.nearest_nodes(price)
            assert bits(native_k.publish(price)) == bits((current, *nodes))
        elif operation == 2:
            tf = rng.choice(('4h', '1D', '1W', '1M', '6M', '1Y'))
            args = (price, tf, '2026-01-01', float(1+rng.randrange(4)))
            assert bits(native_t.add(*args)) == bits(python_t.add(*args))
        else:
            assert bits(native_t.check_touched(price)) == bits(python_t.check_touched(price))
            assert bits(native_t.get_all_by_category()) == bits(python_t.get_all_by_category())


def test_full_wrapper_publication_against_python(monkeypatch):
    vp = importlib.import_module('backend_nautilus.indicators.general.volume_profile')
    source = textwrap.dedent(inspect.getsource(vp.VolumeProfileCalculator.get_indicators))
    fused_trade = 'vp, hvn, lvn, shape, bias = calc.publish(price)\n        if vp:'
    python_trade = ('vp = calc.compute(include_profile=False)\n        if vp:\n'
                    '            levels = calc._sorted_levels()\n'
                    '            hvn, lvn = _find_nearest_nodes(calc._profile, price, levels)\n'
                    '            shape, bias = _classify_shape(calc._profile, vp["vpoc"], levels)')
    fused_kline = 'vp, hvn, lvn = calc.publish(price)\n        if vp:'
    python_kline = ('vp = calc.get_current()\n        if vp:\n'
                    '            hvn, lvn = calc.nearest_nodes(price)')
    assert source.count(fused_trade) == source.count(fused_kline) == 1
    source = source.replace(fused_trade, python_trade).replace(fused_kline, python_kline)
    namespace = dict(vars(vp))
    exec(compile(source, '<python VP oracle>', 'exec'), namespace)
    python_publish = namespace['get_indicators']
    with monkeypatch.context() as patch:
        patch.setattr(vp, '_VPCalculator', vp.PyVPCalculator)
        patch.setattr(vp, '_KlineVPCalculator', vp.PyKlineVPCalculator)
        patch.setattr(vp, 'NakedVPOCTracker', vp.PyNakedVPOCTracker)
        reference = vp.VolumeProfileCalculator()
    native = vp.VolumeProfileCalculator()
    bars = [{'high': 70000.0+i*10.0, 'low': 70000.0+i*10.0,
             'close': 70000.0+i*10.0, 'volume': float(1+i%3)} for i in range(25)]
    for calc in (reference, native):
        calc.update_from_klines_1h(bars)
        calc.update_from_klines_1d(bars)
        for tf in ('4h', '1D', '1W'): calc.seed_trade_based(tf, bars)
        calc.seed_naked_history({'4h': [{'price': 69900.0, 'timeframe': '4h',
                                         'date_formed': '2026-01-01', 'volume': 1.0}]})
    for i in range(300):
        trade = {'timestamp': 1767311100000+i*60000, 'price': 70000.0+(i%25)*10.0,
                 'quantity': 0.1, 'is_buyer_maker': bool(i%2)}
        assert bits(reference.update_trade(trade)) == bits(native.update_trade(trade))
        assert bits(python_publish(reference)) == bits(native.get_indicators())


def test_integer_kline_and_compatibility_views():
    vp = importlib.import_module('backend_nautilus.indicators.general.volume_profile')
    calc = vp._KlineVPCalculator('1M', 'kline_1h', 3)
    calc._klines.append({'high': 105, 'low': 95, 'close': 100, 'volume': 5})
    assert calc._build_profile()['vpoc'] == 100.0
    calc._levels_cache = None
    assert calc._compute()['total_volume'] == 5.0
    assert calc._profile[100.0]['vol'] == 5.0
    tracker = vp.NakedVPOCTracker()
    tracker.add(100.0, '4h', '2026-01-01', 1.0)
    assert tracker._vpocs == tracker.get_all_by_category()


def test_loader_missing_and_wrong_hash(monkeypatch, tmp_path):
    native = importlib.import_module('backend_nautilus.native.vp_native')
    monkeypatch.setattr(native, 'PYD_PATH', tmp_path / 'missing.pyd')
    with pytest.raises(RuntimeError, match='native VP'):
        native.load_native()
    bad = tmp_path / 'wrong.pyd'
    bad.write_bytes(b'not a native module')
    monkeypatch.setattr(native, 'PYD_PATH', bad)
    with pytest.raises(RuntimeError, match='native VP'):
        native.load_native()

@pytest.mark.parametrize("present", [False, True])
def test_bad_native_input_is_rejected_before_extension_loading(monkeypatch, tmp_path, present):
    """An unverified artifact must never reach the extension loader (JD advisory probe)."""
    import importlib

    native = importlib.import_module("backend_nautilus.native.vp_native")
    artifact = tmp_path / "rtb_vp_actor.pyd"
    data = b"wrong bytes"
    if present:
        artifact.write_bytes(data)
    monkeypatch.setattr(native, "PYD_PATH", artifact)

    def unexpected_loader(*args):
        pytest.fail("unverified artifact reached the extension loader")

    monkeypatch.setattr(native, "ExtensionFileLoader", unexpected_loader)
    with pytest.raises(RuntimeError) as caught:
        native.load_native()

    cause = caught.value.__cause__
    if present:
        assert type(cause) is ValueError
        assert str(cause) == f"SHA-256 mismatch for {artifact}"
        assert artifact.read_bytes() == data
    else:
        assert type(cause) is FileNotFoundError
        assert not artifact.exists()
    assert str(caught.value) == f"native VP extension unavailable or invalid: {cause}"
