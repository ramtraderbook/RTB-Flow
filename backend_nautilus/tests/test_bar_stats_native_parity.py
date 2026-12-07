"""Permanent bit-exact BarStats native/reference differential tests."""
import importlib
import pickle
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


def test_randomized_parity_and_checkpoint_continuation():
    module = importlib.import_module('backend_nautilus.indicators.general.bar_stats')
    native = module.BarStatsCalculator()
    reference = module.PyBarStatsCalculator()
    assert type(native) is not type(reference)
    rng = random.Random(190714)
    tfs = ('5m', '15m', '1h', '4h', '1D')
    for i in range(100_000):
        if i % 23 == 0:
            oi = 12345.0 + rng.randrange(-1000, 1000) / 10
            native.update_oi(oi)
            reference.update_oi(oi)
        if i % 313 == 0:
            tf = tfs[(i // 313) % len(tfs)]
            bar = {'open': 100.0, 'high': 101.0, 'low': 99.0, 'close': 100.0,
                   'buy_volume': 1.23445, 'sell_volume': 0.125,
                   'trade_count': 3, 'oi_change': 0.005, 'period_start': i}
            native.push_period_bar(tf, bar)
            reference.push_period_bar(tf, bar)
        trade = {'timestamp': 1767311100000 + i * 31000,
                 'price': 70000.0 + rng.randrange(-200, 201) * 0.1,
                 'quantity': rng.choice((0.00005, 0.00015, 0.125, 0.1, 1.0, 2.5)),
                 'is_buyer_maker': bool(rng.randrange(2))}
        assert bits(native.update_trade(trade)) == bits(reference.update_trade(trade)), i
        if i % 997 == 0:
            for tf in tfs:
                assert bits(native.get_history(tf)) == bits(reference.get_history(tf))
        if i == 50000:
            payload = pickle.dumps(native, protocol=pickle.HIGHEST_PROTOCOL)
            assert payload == pickle.dumps(native, protocol=pickle.HIGHEST_PROTOCOL)
            native = pickle.loads(payload)


@pytest.mark.parametrize('quantity', [0.00005, 0.00015, 0.00025, 0.00035, 1.23445, 1.23455, 2.675, 0.03125, 0.09375])
def test_rounding_ties_match_python(quantity):
    module = importlib.import_module('backend_nautilus.indicators.general.bar_stats')
    native, reference = module.BarStatsCalculator(), module.PyBarStatsCalculator()
    trade = {'timestamp': 1767311100000, 'price': 100.0, 'quantity': quantity,
             'is_buyer_maker': False}
    assert bits(native.update_trade(trade)) == bits(reference.update_trade(trade))


def test_exact_binary_ties_for_two_decimal_percentages():
    module = importlib.import_module('backend_nautilus.indicators.general.bar_stats')
    # The unrounded percent is exactly 0.125 or 0.375, both binary-exact ties.
    for quantity, expected in ((100.125, 0.12), (100.375, 0.38)):
        native, reference = module.BarStatsCalculator(), module.PyBarStatsCalculator()
        for calc in (native, reference):
            for _ in range(3):
                calc.push_period_bar('4h', {'open': 100.0, 'high': 100.0,
                    'low': 100.0, 'close': 100.0, 'buy_volume': 100.0})
        trade = {'timestamp': 1767311100000, 'price': 100.0, 'quantity': quantity,
                 'is_buyer_maker': False}
        actual = native.update_trade(trade)
        assert bits(actual) == bits(reference.update_trade(trade))
        assert actual['4h']['bar_stats_4h_vol_vs_avg_pct'] == expected


def test_loader_missing_and_wrong_hash(monkeypatch, tmp_path):
    loader = importlib.import_module('backend_nautilus.native.vp_native')
    monkeypatch.setattr(loader, 'PYD_PATH', tmp_path / 'missing.pyd')
    with pytest.raises(RuntimeError, match='native VP'):
        loader.load_native()
    bad = tmp_path / 'wrong.pyd'
    bad.write_bytes(b'wrong bytes')
    monkeypatch.setattr(loader, 'PYD_PATH', bad)
    with pytest.raises(RuntimeError, match='native VP'):
        loader.load_native()


@pytest.mark.parametrize('key,value', [('price', float('nan')), ('quantity', float('inf')),
                                      ('quantity', '1'), ('timestamp', 1.5),
                                      ('is_buyer_maker', 'false')])
def test_invalid_trade_rejected_without_state_change(key, value):
    module = importlib.import_module('backend_nautilus.indicators.general.bar_stats')
    calc = module.BarStatsCalculator()
    trade = {'timestamp': 1767311100000, 'price': 100.0, 'quantity': 1.0,
             'is_buyer_maker': False}
    before = pickle.dumps(calc, protocol=pickle.HIGHEST_PROTOCOL)
    trade[key] = value
    with pytest.raises((TypeError, ValueError)):
        calc.update_trade(trade)
    assert pickle.dumps(calc, protocol=pickle.HIGHEST_PROTOCOL) == before
