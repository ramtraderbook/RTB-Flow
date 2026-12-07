"""Exercise the unmodified wrapper with process-local Rust class substitution."""
import sys
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import _native, _bits  # noqa: E402
from backend_nautilus.indicators.general import volume_profile as vp  # noqa: E402
from backend_nautilus.indicators.general.volume_profile_history import naked_vpoc_history  # noqa: E402


def test_wrapper_seed_and_trade(monkeypatch):
    baseline = vp.VolumeProfileCalculator()
    for name in ('_VPCalculator', '_KlineVPCalculator', 'NakedVPOCTracker'):
        monkeypatch.setattr(vp, name, getattr(_native, 'Rust' + name.lstrip('_')))
    candidate = vp.VolumeProfileCalculator()
    ts = 1767311100000
    seed = [{'high': 70000.0+i*10.0, 'low': 70000.0+i*10.0,
             'close': 70000.0+i*10.0, 'volume': 1.0, 'timestamp': ts-i*60000}
            for i in range(12)]
    for c in (baseline, candidate):
        c.update_from_klines_1h(seed)
        c.update_from_klines_1d(seed)
        for tf in ('4h', '1D', '1W'):
            c.seed_current_bar(tf, ts - ts % 14400000, seed)
        c.seed_naked_history({'4h': [{'price': 69900.0, 'timeframe': '4h',
                                    'date_formed': '2026-01-01', 'volume': 1.0}]})
    assert _bits(candidate._naked._get_tolerance('4h', 70000.0)) == _bits(baseline._naked._get_tolerance('4h', 70000.0))
    for tf in ('4h', '1D', '1W', '1M', '6M', '1Y', 'unknown'):
        for price in (70000.0, np.float64(70000.0)):
            actual = candidate._naked._get_tolerance(tf, price)
            expected = baseline._naked._get_tolerance(tf, price)
            assert type(actual) is type(expected) and actual == expected
    for price in (np.float32(70000.0), float('nan'), float('inf')):
        with pytest.raises((TypeError, ValueError)):
            candidate._naked._get_tolerance('4h', price)
    start = ts - ts % 14400000
    frame = pd.DataFrame([{'open_time': start+i*60000, 'high': 70000.0,
                           'low': 70000.0, 'close': 70000.0, 'volume': 1.0}
                          for i in range(300)])
    kwargs = {'tick': vp.TICK_SIZE, 'caps': vp.MAX_NAKED_VPOCS}
    expected_history = naked_vpoc_history(frame, start+300*60000, tolerance=baseline._naked._get_tolerance, **kwargs)
    actual_history = naked_vpoc_history(frame, start+300*60000, tolerance=candidate._naked._get_tolerance, **kwargs)
    assert _bits(actual_history) == _bits(expected_history)
    for i in range(400):
        trade = {'timestamp': ts+i*60000, 'price': 70000.0+(i%17)*10.0,
                 'quantity': 0.1, 'is_buyer_maker': bool(i%2)}
        assert _bits(candidate.update_trade(trade)) == _bits(baseline.update_trade(trade))
        assert _bits(candidate.get_indicators()) == _bits(baseline.get_indicators())
