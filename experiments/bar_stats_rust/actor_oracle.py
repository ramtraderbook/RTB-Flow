"""Offline BarStats actor-stream oracle. Does not read market data or the cache.

Point --calculator to an experimental importable module:Class to test it with
unchanged actor dispatch. This is a fidelity probe, not a Replay benchmark.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
from pathlib import Path
import pickle
import random
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend_nautilus.indicators.general import bar_stats_actor as actor_module
from backend_nautilus.registry.adapter import RegistryAdapter

SEED = 316279
START_MS = 1767311100000
WINDOW_MS = 300_000


class TraceRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.trace = hashlib.sha256()
        self.keys = []
        self.count = 0

    def set(self, key, value):
        super().set(key, value)
        self.keys.append(key)
        # Compare values, not object-identity memo tables. Finite float repr
        # round-trips exactly (including signed zero) and keeps write order.
        self.trace.update(json.dumps((key, value), separators=(',', ':'),
                                     ensure_ascii=True, allow_nan=False).encode('ascii') + b'\n')
        self.count += 1


def inputs(count):
    rng = random.Random(SEED)
    t = START_MS
    for i in range(count):
        # Include duplicate timestamps and hops over complete UTC periods.
        t += 90_000_000 if i and i % 997 == 0 else rng.choice((0, 100, 3800, 31_000))
        yield t, 62_800.0 + rng.randrange(-385, 386) / 10, rng.choice(
            (0.00005, 0.00015, 0.03125, 0.09375, 0.125, 0.2, 1.23445, 2.5)
        ), actor_module.AggressorSide.SELLER if rng.randrange(2) else actor_module.AggressorSide.BUYER


def run(factory, count, restore):
    registry = TraceRegistry()
    lookups = {'covered': 0, 'missing': 0}

    def lookup(ms):
        bucket = ms // WINDOW_MS
        if bucket % 11 in (3, 4, 5):
            lookups['missing'] += 1
            return None
        lookups['covered'] += 1
        return 60000.0 + ((bucket * 17) % 303) / 16

    order = list(actor_module.TIMEFRAMES.items())
    actor = SimpleNamespace(_registry=registry, _bar_stats_calc=factory(),
                            _oi_lookup=SimpleNamespace(get=lookup),
                            _tfs_by_duration=sorted(order, key=lambda it: it[1]),
                            _last_ps_ms=dict.fromkeys(actor_module.TIMEFRAMES, 0),
                            _warned_missing_oi=False)
    key_groups = None
    for i, (ts, price, qty, side) in enumerate(inputs(count)):
        event = SimpleNamespace(ts_event=ts * 1_000_000, price=price, size=qty, aggressor_side=side)
        registry.keys.clear()
        actor_module.BarStatsActor.on_trade_tick(actor, event)
        current = tuple(registry.keys)
        if key_groups is None:
            assert len(current) == len(set(current)) == 46 and current[-1] == 'bar_stats_4h_history'
            key_groups = current
        assert current == key_groups, (i, current)
        if restore and i == count // 2:
            state = pickle.dumps((actor._bar_stats_calc, actor._last_ps_ms, actor._warned_missing_oi), protocol=5)
            assert state == pickle.dumps((actor._bar_stats_calc, actor._last_ps_ms, actor._warned_missing_oi), protocol=5)
            actor._bar_stats_calc, actor._last_ps_ms, actor._warned_missing_oi = pickle.loads(state)
    assert all(lookups.values()) and registry.count == count * 46
    return {'ticks': count, 'writes': registry.count, 'oi': lookups, 'sha256': registry.trace.hexdigest()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--ticks', type=int, default=12000)
    p.add_argument('--calculator', help='Optional experimental module:Factory; no production files are changed.')
    args = p.parse_args()
    if args.ticks < 2000:
        p.error('at least 2000 synthetic ticks needed for gaps and period crossings')
    base = actor_module.BarStatsCalculator
    a, b = run(base, args.ticks, False), run(base, args.ticks, True)
    assert a == b, (a, b)
    report = {'kind': 'synthetic_actor_stream_not_market_timing', 'seed': SEED,
              'python': a, 'python_checkpoint_match': True}
    if args.calculator:
        module, name = args.calculator.split(':', 1)
        candidate = getattr(importlib.import_module(module), name)
        candidate_uninterrupted = run(candidate, args.ticks, False)
        candidate_resumed = run(candidate, args.ticks, True)
        report.update(native=candidate_uninterrupted, native_checkpoint_match=candidate_uninterrupted == candidate_resumed,
                      exact=a == candidate_uninterrupted == candidate_resumed)
    print(json.dumps(report, sort_keys=True))
    return 0 if report.get('exact', True) else 3


if __name__ == '__main__':
    raise SystemExit(main())
