"""Fused publication must match the unmodified wrapper."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import adapter
from backend_nautilus.indicators.general import volume_profile as vp


def test_fused_wrapper(monkeypatch):
    original = vp.VolumeProfileCalculator.get_indicators
    baseline = vp.VolumeProfileCalculator()
    for name in ('_VPCalculator', '_KlineVPCalculator', 'NakedVPOCTracker'):
        monkeypatch.setattr(vp, name, getattr(adapter._native, 'Rust' + name.lstrip('_')))
    monkeypatch.setattr(vp.VolumeProfileCalculator, 'get_indicators', adapter.fused_get_indicators())
    candidate = vp.VolumeProfileCalculator()
    assert adapter._bits(original(baseline)) == adapter._bits(candidate.get_indicators())
    start = 1767311100000
    bars = [{'high': 70000.0+i*10.0, 'low': 70000.0+i*10.0,
             'close': 70000.0+i*10.0, 'volume': float(1+i%3)} for i in range(30)]
    for c in (baseline, candidate):
        c.update_from_klines_1h(bars)
        c.update_from_klines_1d(bars)
        for tf in ('4h', '1D', '1W'):
            c.seed_current_bar(tf, start-start%14400000, bars)
    for i in range(400):
        trade = {'timestamp': start+i*60000, 'price': 70000.0+(i%30)*10.0,
                 'quantity': 0.1, 'is_buyer_maker': bool(i%2)}
        assert adapter._bits(baseline.update_trade(trade)) == adapter._bits(candidate.update_trade(trade))
        assert adapter._bits(original(baseline)) == adapter._bits(candidate.get_indicators())


def test_kline_cache_invalidation():
    c = adapter._native.RustKlineVPCalculator('1M', 'kline_1h', 20)
    bars = [{'high': p, 'low': p, 'close': p, 'volume': v}
            for p,v in [(100.0, 1.0), (110.0, 4.0), (120.0, 1.0)]]
    c.update_from_klines_1h(bars)
    assert c.nearest_nodes(100.0) == (110.0, None)
    assert c.publish(100.0) == (c.get_current(), 110.0, None)
    assert c.candidate_cache_version == c.rebuild_version
    assert c.publish(0.0) == (c.get_current(), None, None)
    c.update_from_klines_1h([dict(b, volume=1.0) for b in bars])
    assert c.nearest_nodes(100.0) == (None, None)
    assert c.candidate_cache_version == c.rebuild_version
