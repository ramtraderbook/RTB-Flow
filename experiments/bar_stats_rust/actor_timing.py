"""Synthetic timing of the unchanged BarStats actor and real registry writes.

Run only after actor_oracle.py passes. This includes Python/Rust crossings but
is not an end-to-end Replay or cache-build benchmark.
"""
from __future__ import annotations

import argparse
import gc
import json
import logging
import statistics
import time
from types import SimpleNamespace

from actor_oracle import WINDOW_MS, actor_module, inputs
from backend_nautilus.registry.adapter import RegistryAdapter
from barstats_probe_native import BarStatsCalculator as Native


def run(factory, ticks):
    ordered = sorted(actor_module.TIMEFRAMES.items(), key=lambda row: row[1])

    def lookup(ms):
        bucket = ms // WINDOW_MS
        return None if bucket % 11 in (3, 4, 5) else 60000.0 + ((bucket * 17) % 303) / 16

    registry = RegistryAdapter()
    actor = SimpleNamespace(_registry=registry, _bar_stats_calc=factory(),
                            _oi_lookup=SimpleNamespace(get=lookup), _tfs_by_duration=ordered,
                            _last_ps_ms=dict.fromkeys(actor_module.TIMEFRAMES, 0),
                            _warned_missing_oi=False)
    started_cpu = time.process_time()
    started_wall = time.perf_counter()
    for tick in ticks:
        actor_module.BarStatsActor.on_trade_tick(actor, tick)
    wall = time.perf_counter() - started_wall
    cpu = time.process_time() - started_cpu
    assert len(registry._store) == 46
    return {'cpu_s': cpu, 'wall_s': wall}, json.dumps(registry._store, allow_nan=False, separators=(',', ':'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ticks', type=int, default=120_000)
    args = parser.parse_args()
    if args.ticks < 2000:
        parser.error('at least 2000 ticks')
    ticks = [SimpleNamespace(ts_event=ts*1_000_000, price=p, size=q, aggressor_side=s)
             for ts, p, q, s in inputs(args.ticks)]
    logging.getLogger(actor_module.__name__).disabled = True
    classes = {'python': actor_module.BarStatsCalculator, 'rust': Native}
    for factory in classes.values():
        run(factory, ticks[:2000])
    samples = {'python': [], 'rust': []}
    reference = None
    for order in [('python', 'rust'), ('rust', 'python'), ('python', 'rust')]:
        for lane in order:
            gc.collect()
            row, values = run(classes[lane], ticks)
            if reference is None:
                reference = values
            assert values == reference, f'final registry differs in lane {lane}'
            samples[lane].append(row)
    medians = {lane: {key: statistics.median(r[key] for r in runs)
                      for key in ('cpu_s', 'wall_s')} for lane, runs in samples.items()}
    delta = {key: 100.0 * (medians['rust'][key] / medians['python'][key] - 1.0)
             for key in ('cpu_s', 'wall_s')}
    print(json.dumps({'kind': 'synthetic_actor_timing_not_replay', 'ticks': args.ticks,
                      'samples': samples, 'medians': medians, 'rust_delta_pct': delta}, indent=2))


if __name__ == '__main__':
    main()
