"""Ordered SweepActor stream oracle: Python SweepDetector vs native drop-in.

Drives the unchanged SweepActor.on_trade_tick/on_bar on a stand-in, records every
registry write in order, repeats with a mid-stream production checkpoint.
Synthetic bursts create real sweeps (>=3 progressing levels, >=0.05 BTC in 100 ms).
"""
from __future__ import annotations

import argparse, hashlib, io, json, random, sys, time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend_nautilus.backtest import state_checkpoint as ckpt
from backend_nautilus.indicators.orderflow import sweep_actor as sa
from backend_nautilus.indicators.orderflow.sweep import SweepDetector
from backend_nautilus.registry.adapter import RegistryAdapter
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

SEED = 314159
START_MS = 1767312000000
TF_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000}


class TraceRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.trace = hashlib.sha256()
        self.count = 0
        self.detected = 0

    def set(self, key, value):
        super().set(key, value)
        if key == 'sweep_detected' and value:
            self.detected += 1
        self.trace.update(json.dumps((key, value), separators=(',', ':'), allow_nan=False).encode('ascii') + b'\n')
        self.count += 1


class Stub:
    on_trade_tick = sa.SweepActor.on_trade_tick
    on_bar = sa.SweepActor.on_bar

    def __init__(self, calc, registry):
        self._calc = calc
        self._registry = registry
        self._last_publish_ts_ms = -sa.SWEEP_PUBLISH_THROTTLE_MS

    def publish_data(self, data_type, snapshot):
        self._registry.set(f'__snapshot_{snapshot.tf}', snapshot.indicators)


def run(factory, ticks, restore):
    rng = random.Random(SEED)
    registry = TraceRegistry()
    actor = Stub(factory(), registry)
    inst = InstrumentId.from_str(sa.INSTRUMENT_ID_STR)
    bar_types = {tf: sa._make_bar_type_agg(inst, tf) for tf in TF_MS}
    ends = {tf: START_MS + ms for tf, ms in TF_MS.items()}
    ts, price, burst = START_MS, 95_000.0, 0
    side = AggressorSide.BUYER
    for i in range(ticks):
        if burst:
            ts += rng.choice((0, 3, 10, 25))
            price += (0.5 if side == AggressorSide.BUYER else -0.5) * rng.choice((0, 1, 2, 4))
            burst -= 1
        else:
            ts += rng.choice((0, 40, 150, 900, 4_000))
            price = max(1.0, price + rng.randrange(-20, 21) * 0.5)
            side = AggressorSide.SELLER if rng.randrange(2) else AggressorSide.BUYER
            if rng.random() < 0.05:
                burst = rng.randrange(3, 12)
        if i % 4000 == 0 and i:
            ts += 2 * 3_600_000
        for tf in TF_MS:
            while ts > ends[tf]:
                actor.on_bar(SimpleNamespace(bar_type=bar_types[tf], ts_event=ends[tf] * 1_000_000,
                                             ts_init=ends[tf] * 1_000_000, close=price))
                ends[tf] += TF_MS[tf]
        size = rng.choice((0.001, 0.004, 0.02, 0.05, 0.3))
        actor.on_trade_tick(SimpleNamespace(ts_event=ts * 1_000_000, price=price, size=size, aggressor_side=side))
        if restore and i == ticks // 2:
            buf = io.BytesIO()
            ckpt._Pickler(buf, registry=registry, actors=[], snapper=object()).dump((actor._calc, actor._last_publish_ts_ms))
            buf.seek(0)
            actor._calc, actor._last_publish_ts_ms = ckpt._Unpickler(buf, registry=registry, actors=[], snapper=None).load()
    return {'ticks': ticks, 'writes': registry.count, 'detected_publishes': registry.detected,
            'sha256': registry.trace.hexdigest()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--ticks', type=int, default=40_000)
    p.add_argument('--timing', action='store_true')
    a = p.parse_args()
    from sweep_probe_native import NativeSweepDetector
    ref = run(SweepDetector, a.ticks, False)
    report = {'kind': 'synthetic_actor_stream_not_market_timing', 'seed': SEED, 'python': ref,
              'python_checkpoint_match': run(SweepDetector, a.ticks, True) == ref,
              'native': run(NativeSweepDetector, a.ticks, False),
              'native_checkpoint': run(NativeSweepDetector, a.ticks, True)}
    report['exact'] = (report['native'] == ref == report['native_checkpoint'] and report['python_checkpoint_match']
                       and ref['detected_publishes'] > 0)
    if a.timing:
        walls = {'python': [], 'native': []}
        for order in (('python', 'native'), ('native', 'python'), ('python', 'native')):
            for lane in order:
                t = time.perf_counter()
                run(SweepDetector if lane == 'python' else NativeSweepDetector, a.ticks, False)
                walls[lane].append(time.perf_counter() - t)
        med = {k: sorted(v)[1] for k, v in walls.items()}
        report['timing'] = {'walls': walls, 'medians': med, 'reduction_pct': 100 * (1 - med['native'] / med['python'])}
    print(json.dumps(report, indent=2))
    return 0 if report['exact'] else 3


if __name__ == '__main__':
    raise SystemExit(main())
