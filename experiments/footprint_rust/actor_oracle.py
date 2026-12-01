"""Ordered FootprintActor stream oracle: Python calculator vs native drop-in.

Drives the unchanged FootprintActor methods (on_trade_tick, _publish_live_indicators,
on_bar) on a stand-in object, records EVERY registry write in order, and repeats with
a mid-stream checkpoint through the production state_checkpoint pickler.
No market data, cache or engine is used.
"""
from __future__ import annotations

import argparse, hashlib, io, json, random, sys, time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend_nautilus.backtest import state_checkpoint as ckpt
from backend_nautilus.indicators.orderflow import footprint_actor as fa
from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator, TIMEFRAMES
from backend_nautilus.registry.adapter import RegistryAdapter
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

SEED = 271828
START_MS = 1767312000000  # 2026-01-02 00:00 UTC (aligned to every TF)


class TraceRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.trace = hashlib.sha256()
        self.count = 0

    def set(self, key, value):
        super().set(key, value)
        self.trace.update(json.dumps((key, value), separators=(',', ':'), allow_nan=False).encode('ascii') + b'\n')
        self.count += 1


class Stub:
    on_trade_tick = fa.FootprintActor.on_trade_tick
    _publish_live_indicators = fa.FootprintActor._publish_live_indicators
    on_bar = fa.FootprintActor.on_bar
    _open_all_periods = fa.FootprintActor._open_all_periods

    def __init__(self, calc, registry):
        self._calc = calc
        self._registry = registry
        self._replay_start_ms = START_MS
        self._last_live_publish_ts_ms = -fa.FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS
        self.published = []

    def publish_data(self, data_type, snapshot):  # replaces the Nautilus message bus
        self._registry.set(f'__snapshot_{snapshot.tf}', snapshot.indicators)


def klines(rng, n):
    out = []
    for _ in range(n):
        low = 95_000.0 + rng.randrange(-300, 300)
        out.append({'low': low, 'high': low + rng.randrange(0, 120), 'volume': rng.choice((0.0, 1.5, 3.25, 12.0)),
                    'taker_buy_base_vol': rng.choice((0.0, 0.5, 2.0, 20.0))})
    return out


def run(factory, ticks, restore):
    rng = random.Random(SEED)
    registry = TraceRegistry()
    actor = Stub(factory(), registry)
    actor._open_all_periods(START_MS)
    for tf in fa._ALL_TFS:  # seeding happens before any trade, as in on_start
        actor._calc.seed_live_bar_from_klines(tf, klines(rng, 3))
    bar_types = {tf: fa._make_bar_type_agg(InstrumentId.from_str(fa.INSTRUMENT_ID_STR), tf) for tf in fa._ALL_TFS}
    ends = {tf: START_MS + TIMEFRAMES[tf] * 1000 for tf in fa._ALL_TFS}
    ts, price = START_MS, 95_000.0
    for i in range(ticks):
        ts += rng.choice((0, 50, 400, 2_500, 30_000))
        if i % 1500 == 0 and i:
            ts += 3 * 3_600_000  # skip whole periods
        for tf in fa._ALL_TFS:  # close every elapsed period before the trade, like bar events
            while ts > ends[tf]:
                actor.on_bar(SimpleNamespace(bar_type=bar_types[tf], ts_event=ends[tf] * 1_000_000,
                                             ts_init=ends[tf] * 1_000_000, close=price))
                ends[tf] += TIMEFRAMES[tf] * 1000
        price = max(1.0, price + rng.randrange(-60, 61) * 0.5)
        size = rng.choice((0.001, 0.003, 0.01, 0.125, 0.5, 2.0))
        side = AggressorSide.SELLER if rng.randrange(2) else AggressorSide.BUYER
        actor.on_trade_tick(SimpleNamespace(trade_id=f't{i}', ts_event=ts * 1_000_000, price=price, size=size,
                                            aggressor_side=side))
        if restore and i == ticks // 2:
            buf = io.BytesIO()
            ckpt._Pickler(buf, registry=registry, actors=[], snapper=object()).dump(
                (actor._calc, actor._last_live_publish_ts_ms))
            buf.seek(0)
            actor._calc, actor._last_live_publish_ts_ms = ckpt._Unpickler(
                buf, registry=registry, actors=[], snapper=None).load()
    return {'ticks': ticks, 'writes': registry.count, 'sha256': registry.trace.hexdigest()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--ticks', type=int, default=20_000)
    p.add_argument('--timing', action='store_true', help='alternate lanes three times and report wall medians')
    a = p.parse_args()
    from footprint_probe_native import NativeFootprintCalculator
    ref = run(FootprintCalculator, a.ticks, False)
    report = {'kind': 'synthetic_actor_stream_not_market_timing', 'seed': SEED, 'python': ref,
              'python_checkpoint_match': run(FootprintCalculator, a.ticks, True) == ref,
              'native': run(NativeFootprintCalculator, a.ticks, False),
              'native_checkpoint': run(NativeFootprintCalculator, a.ticks, True)}
    report['exact'] = report['native'] == ref == report['native_checkpoint'] and report['python_checkpoint_match']
    if a.timing:
        walls = {'python': [], 'native': []}
        for order in (('python', 'native'), ('native', 'python'), ('python', 'native')):
            for lane in order:
                t = time.perf_counter()
                run(FootprintCalculator if lane == 'python' else NativeFootprintCalculator, a.ticks, False)
                walls[lane].append(time.perf_counter() - t)
        med = {k: sorted(v)[1] for k, v in walls.items()}
        report['timing'] = {'walls': walls, 'medians': med, 'reduction_pct': 100 * (1 - med['native'] / med['python'])}
    print(json.dumps(report, indent=2))
    return 0 if report['exact'] else 3


if __name__ == '__main__':
    raise SystemExit(main())
