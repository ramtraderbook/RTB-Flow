"""Compare old and fused experimental wrapper publication on identical state."""
import json
from pathlib import Path
import sys
from statistics import median
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import adapter
from backend_nautilus.indicators.general import volume_profile as vp


def main():
    old = vp.VolumeProfileCalculator.get_indicators
    for name in ('_VPCalculator', '_KlineVPCalculator', 'NakedVPOCTracker'):
        setattr(vp, name, getattr(adapter._native, 'Rust' + name.lstrip('_')))
    fused = adapter.fused_get_indicators()
    bars = [{'high': 70000.0+i*10.0, 'low': 70000.0+i*10.0,
             'close': 70000.0+i*10.0, 'volume': float(1+i%5)} for i in range(100)]
    def make():
        c = vp.VolumeProfileCalculator()
        c.update_from_klines_1h(bars)
        c.update_from_klines_1d(bars)
        for tf in ('4h', '1D', '1W'): c.seed_trade_based(tf, bars)
        c.update_trade({'timestamp': 1767311100000, 'price': 70400.0,
                        'quantity': 1.0, 'is_buyer_maker': False})
        return c
    a, b = make(), make()
    assert adapter._bits(old(a)) == adapter._bits(fused(b))
    samples = {'old': [], 'fused': []}
    for order in (('old', 'fused'), ('fused', 'old'), ('old', 'fused')):
        for mode in order:
            calc = make()
            fn = old if mode == 'old' else fused
            start = perf_counter()
            for _ in range(10000): fn(calc)
            samples[mode].append(perf_counter()-start)
    data = {'publishes_per_run': 10000, 'profile_bins': 100, 'seconds': samples,
            'median_seconds': {k: median(v) for k,v in samples.items()}}
    out = Path(__file__).parent / 'results' / 'fused_publish_bench.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(data, indent=2))


if __name__ == '__main__': main()
