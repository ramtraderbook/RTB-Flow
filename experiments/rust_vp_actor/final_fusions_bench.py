"""Synthetic old-fused versus complete-publication and batched-tick timings."""
import json
from pathlib import Path
import sys
from statistics import median
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import adapter
from backend_nautilus.indicators.general import volume_profile as vp


def main():
    old_tick = vp.VolumeProfileCalculator.update_trade
    for name in ('_VPCalculator', '_KlineVPCalculator', 'NakedVPOCTracker'):
        setattr(vp, name, getattr(adapter._native, 'Rust' + name.lstrip('_')))
    old_publish = adapter.fused_get_indicators()
    new_tick = adapter.fused_update_trade(adapter._native)
    new_publish = adapter._native.full_publish
    bars = [{'high': 70000.0+i*10.0, 'low': 70000.0+i*10.0,
             'close': 70000.0+i*10.0, 'volume': float(1+i%5)} for i in range(100)]
    start = 1767311100000
    def make():
        c = vp.VolumeProfileCalculator()
        c.update_from_klines_1h(bars)
        c.update_from_klines_1d(bars)
        for tf in ('4h', '1D', '1W'): c.seed_trade_based(tf, bars)
        c.seed_naked_history({'4h': [{'price': 69000.0, 'timeframe': '4h', 'date_formed': '2026-01-01', 'volume': 1.0}]})
        old_tick(c, {'timestamp': start, 'price': 70400.0, 'quantity': 1.0, 'is_buyer_maker': False})
        return c
    def trade(i):
        return {'timestamp': start+250*(i+1), 'price': 70000.0+(i%50)*10.0,
                'quantity': 0.1, 'is_buyer_maker': bool(i%2)}
    a, b = make(), make()
    for i in range(1000):
        t = trade(i)
        assert adapter._bits(old_tick(a, t)) == adapter._bits(new_tick(b, t))
        assert adapter._bits(old_publish(a)) == adapter._bits(new_publish(b))
    result = {}
    for kind, count, methods in (('publish', 10000, (old_publish, new_publish)), ('tick', 100000, (old_tick, new_tick))):
        samples = {'old': [], 'new': []}
        for order in ((0,1), (1,0), (0,1)):
            for index in order:
                c = make(); fn = methods[index]; begin = perf_counter()
                if kind == 'publish':
                    for _ in range(count): fn(c)
                else:
                    for i in range(count): fn(c, trade(i))
                samples['old' if index == 0 else 'new'].append(perf_counter()-begin)
        result[kind] = {'operations_per_run': count, 'seconds': samples,
                        'median_seconds': {key: median(value) for key,value in samples.items()}}
    out = Path(__file__).parent / 'results' / 'final_fusions_bench.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(result, indent=2))


if __name__ == '__main__': main()
