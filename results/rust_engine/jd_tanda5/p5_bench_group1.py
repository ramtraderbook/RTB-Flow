import logging
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from nautilus_trader.model.enums import AggressorSide
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.indicators import native_engine_actor as nea
from backend_nautilus.indicators.general import funding_actor as fa, oi_tracker_actor as oia, net_positions_actor as npa

logging.disable(logging.CRITICAL)
class FakeLookup:
    def __init__(self, data_dir=None, symbol=None): self.map = {}
    def get(self, ts): return self.map.get((ts // 300000) * 300000)
oia.OILookup = FakeLookup
nea.OILookup = FakeLookup
T0 = 1_785_100_000_000
N = 400_000
ticks = [SimpleNamespace(ts_event=(T0 + i * 200) * 1_000_000, price=95000.0 + i % 50, size=0.01, aggressor_side=AggressorSide.BUYER) for i in range(N)]
rows = {(T0 // 300000 - 3000 + k) * 300000: 80000.0 + k for k in range(3400)}
nprows = [dict(timestamp=T0 + k * 300000, longAccount=0.5, shortAccount=0.5, longShortRatio=1.0 + k * 1e-4) for k in range(300)]
npa.NetPositionsActor._load_recorded_events = lambda self: setattr(self, '_events', [dict(r) for r in nprows])

def bench(actor):
    start = time.perf_counter()
    for tick in ticks: actor.on_trade_tick(tick)
    return time.perf_counter() - start

def make(slot, tmp):
    left, right = RegistryAdapter(), RegistryAdapter()
    if slot == 'oi_tracker':
        py = oia.OITrackerActor(left, data_dir=tmp, date_from_ms=T0)
        native = nea.NativeEngineActor(right, data_dir=tmp, slot=slot, replay_start_ms=T0)
        for actor in (py, native):
            actor._oi_lookup.map.update(rows)
            actor._seed_from_oi_lookup()
    elif slot == 'funding':
        py = fa.FundingActor(left, data_dir=tmp)
        native = nea.NativeEngineActor(right, data_dir=tmp, slot=slot)
        events = [dict(funding_rate=1e-4, next_funding_time=T0 + 28_800_000, timestamp=T0 + k * 1_800_000) for k in range(48)]
        py.seed_mark_events(events)
        native.seed_mark_events(events)
    else:
        py = npa.NetPositionsActor(left, data_dir=tmp, replay_start_ms=T0)
        native = nea.NativeEngineActor(right, data_dir=tmp, slot=slot, replay_start_ms=T0)
    return py, native

with tempfile.TemporaryDirectory() as directory:
    for slot in ('oi_tracker', 'funding', 'net_positions'):
        best = [float('inf'), float('inf')]
        for _ in range(3):
            py, native = make(slot, Path(directory))
            best[0] = min(best[0], bench(py))
            best[1] = min(best[1], bench(native))
        print(f'{slot}: {N} ticks python {best[0]:.3f}s native {best[1]:.3f}s ratio {best[1]/best[0]:.2f}x', flush=True)
    # Time each steady-state host phase separately; loop overhead is included.
    _, host = make('oi_tracker', Path(directory))
    host.on_trade_tick(ticks[0])
    ts = ticks[0].ts_event // 1_000_000
    price = float(ticks[0].price)
    phases = {
        'timestamp_and_price': lambda t: (t.ts_event // 1_000_000, float(t.price)),
        'period_arithmetic': lambda t: (t.ts_event // 1_000_000 // 300_000) * 300_000,
        'period_warning_getter': lambda t: host._engine.oi_tracker_period_warning(),
        'begin_trade': lambda t: host._engine.oi_tracker_begin_trade(ts, price),
    }
    for name, phase in phases.items():
        samples = []
        for _ in range(3):
            start = time.perf_counter()
            for tick in ticks: phase(tick)
            samples.append(time.perf_counter() - start)
        print(f'oi_phase {name}: {min(samples):.3f}s (loop and call overhead included)', flush=True)
