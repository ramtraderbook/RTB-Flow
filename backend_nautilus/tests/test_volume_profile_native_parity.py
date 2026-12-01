"""Permanent fail-closed native VP and Python-oracle parity checks."""
import importlib
import pickle
import inspect
import textwrap
from types import SimpleNamespace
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


def test_pickle_roundtrip_and_shared_tracker_identity():
    vp = importlib.import_module('backend_nautilus.indicators.general.volume_profile')
    trade = vp._VPCalculator('4h', max_bars=3)
    kline = vp._KlineVPCalculator('1M', 'kline_1h', 3)
    tracker = vp.NakedVPOCTracker()
    py_trade = vp.PyVPCalculator('4h', max_bars=3)
    py_kline = vp.PyKlineVPCalculator('1M', 'kline_1h', 3)
    py_tracker = vp.PyNakedVPOCTracker()
    bars = [{'high': p, 'low': p, 'close': p, 'volume': v}
            for p, v in ((100.0, 1.0), (110.0, 4.0), (120.0, 1.0))]
    for t in (trade, py_trade):
        t._bar_start_ms = 123456
        t.add_trade(100.0, 0.1, False)
        t.on_bar_close()
        t.add_trade(110.0, 0.2, True)
    for k in (kline, py_kline): k.update_from_klines_1h(bars)
    for t in (tracker, py_tracker): t.add(100.0, '4h', '2026-01-01', 1.0)
    trade.extra = {'tracker': tracker, 'self': trade}
    kline.extra = {'tracker': tracker}
    from backend_nautilus.backtest.state_checkpoint import actor_names, capture_state, restore_state
    actors = [SimpleNamespace(calc=trade, tracker=tracker), SimpleNamespace(calc=kline, tracker=tracker)]
    registry = SimpleNamespace(_store={'tracker': tracker})
    snapper = SimpleNamespace(tracker=tracker)
    payload = capture_state(actors, registry, snapper)
    fresh = [SimpleNamespace(), SimpleNamespace()]
    new_registry = SimpleNamespace(_store={})
    new_snapper = SimpleNamespace()
    restore_state(payload, fresh, new_registry, new_snapper, expected_actor_names=actor_names(actors))
    shared = fresh[0].tracker
    assert shared is fresh[1].tracker is new_registry._store['tracker'] is new_snapper.tracker
    assert fresh[0].calc.extra['tracker'] is shared
    assert fresh[1].calc.extra['tracker'] is shared
    assert bits(fresh[0].calc.compute()) == bits(trade.compute())
    assert bits(fresh[1].calc.nearest_nodes(115.0)) == bits(kline.nearest_nodes(115.0))
    bundle = (trade, kline, tracker, tracker, kline._klines, kline.get_current(), trade.__dict__, kline.__dict__)
    serialized = pickle.dumps(bundle, protocol=pickle.HIGHEST_PROTOCOL)
    assert serialized == pickle.dumps(bundle, protocol=pickle.HIGHEST_PROTOCOL)
    clone_trade, clone_kline, clone_tracker, duplicate, klines_alias, current_alias, trade_dict, kline_dict = pickle.loads(serialized)
    py_instance = SimpleNamespace(value=1)
    py_clone, py_dict = pickle.loads(pickle.dumps((py_instance, py_instance.__dict__)))
    assert (clone_trade.__dict__ is trade_dict) == (py_clone.__dict__ is py_dict)
    assert (clone_kline.__dict__ is kline_dict) == (py_clone.__dict__ is py_dict)
    assert clone_trade.__dict__ == trade_dict
    assert clone_kline.__dict__ == kline_dict
    assert clone_tracker is duplicate
    assert clone_trade.extra['self'] is clone_trade
    assert clone_kline._klines is klines_alias
    assert clone_kline.get_current() is current_alias
    assert clone_kline.rebuild_version == kline.rebuild_version
    assert clone_kline.candidate_cache_version == kline.candidate_cache_version
    assert bits(clone_kline.get_current()) == bits(kline.get_current()) == bits(py_kline.get_current())
    assert bits(clone_kline.nearest_nodes(115.0)) == bits(kline.nearest_nodes(115.0)) == bits(py_kline.nearest_nodes(115.0))
    assert bits(clone_trade.__reduce__()[2]['closed']) == bits(trade.__reduce__()[2]['closed']) == bits(list(py_trade._bar_profiles))
    assert clone_trade.extra['tracker'] is clone_tracker
    assert clone_kline.extra['tracker'] is clone_tracker
    assert clone_trade._bar_start_ms == trade._bar_start_ms
    for t in (trade, clone_trade, py_trade): t.add_trade(120.0, 0.3, False)
    assert bits(trade.compute()) == bits(clone_trade.compute()) == bits(py_trade.compute())
    assert bits(trade.on_bar_close()) == bits(clone_trade.on_bar_close()) == bits(py_trade.on_bar_close())
    for k in (kline, clone_kline, py_kline): k.update_from_klines_1d(bars[1:])
    assert bits(kline.get_current()) == bits(clone_kline.get_current()) == bits(py_kline.get_current())
    assert bits(kline.nearest_nodes(115.0)) == bits(clone_kline.nearest_nodes(115.0)) == bits(py_kline.nearest_nodes(115.0))
    assert bits(tracker.check_touched(100.0)) == bits(clone_tracker.check_touched(100.0)) == bits(py_tracker.check_touched(100.0))


@pytest.mark.parametrize('method', ['seed_current_bar', 'seed_trade_based'])
@pytest.mark.parametrize('field', ['high', 'low', 'close', 'volume'])
def test_nan_kline_seed_matches_python_reference(monkeypatch, method, field):
    vp = importlib.import_module('backend_nautilus.indicators.general.volume_profile')
    bars = [dict(high=110.0, low=90.0, close=100.0, volume=5.0),
            dict(high=120.0, low=100.0, close=110.0, volume=3.0)]
    bars[1][field] = float('nan')
    native = vp.VolumeProfileCalculator()
    with monkeypatch.context() as patch:
        patch.setattr(vp, '_VPCalculator', vp.PyVPCalculator)
        patch.setattr(vp, '_KlineVPCalculator', vp.PyKlineVPCalculator)
        patch.setattr(vp, 'NakedVPOCTracker', vp.PyNakedVPOCTracker)
        reference = vp.VolumeProfileCalculator()
    args = ('4h', 123, bars) if method == 'seed_current_bar' else ('4h', bars)
    getattr(reference, method)(*args)
    getattr(native, method)(*args)
    assert bits(native._trade_calcs['4h'].compute()) == bits(reference._trade_calcs['4h'].compute())


def test_broken_native_loader_is_import_error(monkeypatch, tmp_path):
    native = importlib.import_module('backend_nautilus.native.vp_native')
    monkeypatch.setattr(native, 'PYD_PATH', tmp_path / 'missing.pyd')
    with pytest.raises(ImportError, match='native VP extension unavailable or invalid') as caught:
        native.load_native()
    assert isinstance(caught.value.__cause__, FileNotFoundError)


def test_loader_hashes_and_loads_private_copy(monkeypatch, tmp_path):
    from hashlib import sha256
    from pathlib import Path
    native = importlib.import_module('backend_nautilus.native.vp_native')
    source = tmp_path / 'rtb_vp_actor.pyd'
    data = b'verified extension bytes'
    source.write_bytes(data)
    monkeypatch.setattr(native, 'PYD_PATH', source)
    monkeypatch.setattr(native, 'PINNED_SHA256', sha256(data).hexdigest())
    seen = []
    class Loader:
        name = 'rtb_vp_actor'
        def __init__(self, name, path):
            copied = Path(path)
            seen.append(copied)
            source.write_bytes(b'changed after verification')
            assert copied != source
            assert copied.read_bytes() == data
        def exec_module(self, module):
            pass
    monkeypatch.setattr(native, 'ExtensionFileLoader', Loader)
    monkeypatch.setattr(native, 'spec_from_loader', lambda *args: object())
    monkeypatch.setattr(native, 'module_from_spec', lambda spec: SimpleNamespace(
        RustVPCalculator=object, RustKlineVPCalculator=object, RustNakedVPOCTracker=object))
    native.load_native()
    assert len(seen) == 1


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
    with pytest.raises(ImportError, match='native VP'):
        native.load_native()
    bad = tmp_path / 'wrong.pyd'
    bad.write_bytes(b'not a native module')
    monkeypatch.setattr(native, 'PYD_PATH', bad)
    with pytest.raises(ImportError, match='native VP'):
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
    with pytest.raises(ImportError) as caught:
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

def test_kline_update_paths_skip_nan_rows_like_python(volume_profile_module=None):
    """JD round 2: window FIRST, filter SECOND; NaN rows in 1h/1D updates match Python."""
    import math
    import backend_nautilus.indicators.general.volume_profile as vp

    def rows(count, base=100.0):
        return [dict(high=base + i, low=base + i - 1, close=base + i - 0.5, volume=1.0 + i % 3,
                     timestamp=i) for i in range(count)]

    nan_row = dict(high=float('nan'), low=float('nan'), close=float('nan'), volume=1.0, timestamp=999)
    for method, count, fed_tfs in (("update_from_klines_1h", 730, ("1M",)),
                                   ("update_from_klines_1d", 400, ("6M", "1Y"))):
        data = rows(count)
        data[5] = dict(nan_row)          # outside the 1M window for 1h (730-720=10)
        data[-3] = dict(nan_row)         # inside every window
        native = vp.VolumeProfileCalculator()
        getattr(native, method)(data)    # must not raise
        for tf in fed_tfs:
            calc = native._kline_calcs[tf]
            current = calc.get_current()
            assert current and all(not math.isnan(v) for v in current.values()
                                   if isinstance(v, float)), (method, tf)


def test_loader_sweeps_stale_copies(monkeypatch, tmp_path):
    """JD round 2: stale per-process copies from dead processes are removed."""
    import importlib
    import tempfile as _tempfile

    native = importlib.import_module("backend_nautilus.native.vp_native")
    monkeypatch.setattr(_tempfile, "gettempdir", lambda: str(tmp_path))
    import os
    import time
    stale = tmp_path / "rtb_vp_actor_dead.pyd"
    stale.write_bytes(b"stale")
    os.utime(stale, (time.time() - 3600, time.time() - 3600))
    fresh = tmp_path / "rtb_vp_actor_sibling.pyd"
    fresh.write_bytes(b"just written by a concurrent start")
    foreign = tmp_path / "other_artifact.pyd"
    foreign.write_bytes(b"foreign")
    native._sweep_stale_copies()
    assert not stale.exists()
    assert fresh.exists()  # JD-B-R2-001: in-flight sibling copies survive
    assert foreign.exists()

