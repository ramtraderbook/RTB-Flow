"""Synthetic, isolated VP microbenchmark; no replay or deployment claims."""
import json
from pathlib import Path
import sys
from statistics import median
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from adapter import _native
from backend_nautilus.indicators.general import volume_profile as vp

N = 1_000_000
PUBLISH_EVERY = 100


def run(kind):
    calc = _native.RustVPCalculator('4h') if kind == 'rust' else vp._VPCalculator('4h')
    start = perf_counter()
    for i in range(N):
        price = 70000.0 + (i % 40) * 10.0
        calc.add_trade(price, 0.1, bool(i & 1))
        if i % PUBLISH_EVERY == 0:
            if kind == 'rust':
                calc.publish(price)
            else:
                value = calc.compute(False)
                if value:
                    levels = calc._sorted_levels()
                    vp._find_nearest_nodes(calc._profile, price, levels)
                    vp._classify_shape(calc._profile, value['vpoc'], levels)
    return perf_counter() - start


def main():
    samples = {'python': [], 'rust': []}
    for pair in (('python', 'rust'), ('rust', 'python'), ('python', 'rust')):
        for kind in pair:
            samples[kind].append(run(kind))
    report = {'operations_per_run': N, 'publish_every': PUBLISH_EVERY,
              'order': ['python', 'rust', 'rust', 'python', 'python', 'rust'],
              'seconds': samples, 'median_seconds': {k: median(v) for k, v in samples.items()}}
    destination = Path(__file__).parent / 'results' / 'microbench.json'
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
