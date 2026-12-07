"""Final experimental fusions: compare against untouched wrapper behavior."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import adapter
from backend_nautilus.indicators.general import volume_profile as vp


def test_complete_fused_publication(monkeypatch):
    original_update = vp.VolumeProfileCalculator.update_trade
    original_get = vp.VolumeProfileCalculator.get_indicators
    reference = vp.VolumeProfileCalculator()
    for name in ('_VPCalculator', '_KlineVPCalculator', 'NakedVPOCTracker'):
        monkeypatch.setattr(vp, name, getattr(adapter._native, 'Rust' + name.lstrip('_')))
    candidate = vp.VolumeProfileCalculator()
    seed = [{'high': 70000.0+i*10.0, 'low': 70000.0+i*10.0,
             'close': 70000.0+i*10.0, 'volume': float(1+i%3)} for i in range(25)]
    for c in (reference, candidate):
        c.update_from_klines_1h(seed)
        c.update_from_klines_1d(seed)
        for tf in ('4h', '1D', '1W'): c.seed_trade_based(tf, seed)
        c.seed_naked_history({'4h': [{'price': 69900.0, 'timeframe': '4h', 'date_formed': '2026-01-01', 'volume': 1.0}]})
    for i in range(200):
        trade = {'timestamp': 1767311100000+i*60000, 'price': 70000.0+(i%25)*10.0,
                 'quantity': 0.1, 'is_buyer_maker': bool(i%2)}
        original_update(reference, trade)
        original_update(candidate, trade)
        assert adapter._bits(original_get(reference)) == adapter._bits(adapter._native.full_publish(candidate))


def test_both_fusions_installed(monkeypatch):
    original_update = vp.VolumeProfileCalculator.update_trade
    original_get = vp.VolumeProfileCalculator.get_indicators
    reference = vp.VolumeProfileCalculator()
    for name in ('_VPCalculator', '_KlineVPCalculator', 'NakedVPOCTracker'):
        monkeypatch.setattr(vp, name, getattr(adapter._native, 'Rust' + name.lstrip('_')))
    monkeypatch.setattr(vp.VolumeProfileCalculator, 'update_trade', adapter.fused_update_trade(adapter._native))
    monkeypatch.setattr(vp.VolumeProfileCalculator, 'get_indicators', lambda self: adapter._native.full_publish(self))
    candidate = vp.VolumeProfileCalculator()
    for i in range(240):
        trade = {'timestamp': 1767311100000+i*3600000, 'price': 70000.0+(i%17)*10.0,
                 'quantity': 0.1, 'is_buyer_maker': bool(i%2)}
        assert adapter._bits(original_update(reference, trade)) == adapter._bits(candidate.update_trade(trade))
        assert adapter._bits(original_get(reference)) == adapter._bits(candidate.get_indicators())


def test_fused_tick_across_boundaries(monkeypatch):
    original_update = vp.VolumeProfileCalculator.update_trade
    original_get = vp.VolumeProfileCalculator.get_indicators
    reference = vp.VolumeProfileCalculator()
    for name in ('_VPCalculator', '_KlineVPCalculator', 'NakedVPOCTracker'):
        monkeypatch.setattr(vp, name, getattr(adapter._native, 'Rust' + name.lstrip('_')))
    monkeypatch.setattr(vp.VolumeProfileCalculator, 'update_trade', adapter.fused_update_trade(adapter._native))
    candidate = vp.VolumeProfileCalculator()
    start = 1767311100000
    for i in range(600):
        trade = {'timestamp': start + i*60000, 'price': 70000.0 + (i%21)*10.0,
                 'quantity': 0.1, 'is_buyer_maker': bool(i%2)}
        assert adapter._bits(original_update(reference, trade)) == adapter._bits(candidate.update_trade(trade))
        assert adapter._bits(original_get(reference)) == adapter._bits(original_get(candidate))
    # Advance across several UTC day and ISO-week boundaries, preserving a
    # pre-seeded naked level and checking both the update and publication.
    for i in range(220):
        trade = {'timestamp': start + 600*60000 + i*3600000,
                 'price': 69900.0 + (i%21)*10.0,
                 'quantity': 0.2, 'is_buyer_maker': bool(i%2)}
        assert adapter._bits(original_update(reference, trade)) == adapter._bits(candidate.update_trade(trade))
        assert adapter._bits(original_get(reference)) == adapter._bits(adapter._native.full_publish(candidate))
