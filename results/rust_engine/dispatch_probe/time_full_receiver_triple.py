"""Synthetic, isolated full-receiver benchmark; not an API or production timing."""
import hashlib
import importlib.util
from importlib.machinery import ExtensionFileLoader
import json
import os
from pathlib import Path
import pickle
import statistics
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from fnmatch import fnmatchcase
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
DLL = Path('C:/Users/Administrator/AppData/Local/Temp/2/gpVJeB6a/shared-engine-three-f28her4j/rtb_indicator_engine.pyd')
SHA = 'ca2f5e206a1640b0b257cfa4f539afa678f37b91b5e809ca5f6072a89d67a590'
TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'
N = 12000


def child(lane, verify):
    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
    from nautilus_trader.model.objects import Money
    from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS, full_actor_plan
    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.data.catalog_helpers import make_instrument
    import backend_nautilus.indicators.native_engine_actor as host_module
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.tests.rust_engine_oracle.recorder import canonical

    assert hashlib.sha256(DLL.read_bytes()).hexdigest() == SHA
    loader = ExtensionFileLoader('rtb_indicator_engine', str(DLL))
    spec = importlib.util.spec_from_file_location(loader.name, DLL, loader=loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    assert hasattr(mod.IndicatorEngine, 'experimental_extras_velocity_level_rejection_dispatch')
    os.environ['RTB_NATIVE_ENGINE'] = ','.join(sorted(SUPPORTED_NATIVE_SLOTS))
    original_loader = host_module.load_native
    host_module.load_native = lambda *_: SimpleNamespace(IndicatorEngine=mod.IndicatorEngine)
    Host = host_module.NativeEngineActor
    original_start = Host.on_start
    instrument = make_instrument()
    registry = RegistryAdapter()
    writes = []
    if verify:
        original_set = registry.set
        def record(key, value):
            original_set(key, value)
            writes.append((canonical(key), canonical(value)))
        registry.set = record
    with tempfile.TemporaryDirectory(prefix='triple-receiver-') as root:
        try:
            actors, strategy = build_raw_actors_and_strategy(registry, Path(root), instrument.id, 1785542400000, root, BacktestConfig(strategy_file=''), actor_plan=full_actor_plan(), cache_build=True)
        finally:
            host_module.load_native = original_loader
        hosts = [a for a in actors if isinstance(a, Host)]
        assert len(hosts) == 27 and all(h._engine is hosts[0]._engine for h in hosts)
        engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('FULL-TIMING-001'), logging=LoggingConfig(log_level='ERROR')))
        engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN, base_currency=USDT, starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
        engine.add_instrument(instrument)
        handlers = []
        index = [None]
        counts = {'ticks': 0, 'fusion': 0, 'extraction': 0, 'delivery': 0}
        def extract(tick):
            if verify: counts['extraction'] += 1
            return (tick.ts_event, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER)
        def deliver(slot, effects):
            if verify: counts['delivery'] += 1
            if slot == 'extras': extras._apply_extras(effects)
            else:
                assert slot in ('velocity', 'level_rejection')
                for key, value in effects: registry.set(key, value)
        def receive(tick):
            if verify: counts['ticks'] += 1
            i = 0
            while i < len(handlers):
                if lane == 'triple' and i == index[0]:
                    if verify: counts['fusion'] += 1
                    extras._engine.experimental_extras_velocity_level_rejection_dispatch(tick.ts_event, tick.ts_init, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER, tick, deliver, extract)
                    i += 3
                else:
                    handlers[i](tick)
                    i += 1
        def start_host(self):
            original_start(self)
            matches = [s for s in self.msgbus.subscriptions() if fnmatchcase(TOPIC, s.topic) and getattr(s.handler, '__self__', None) is self and getattr(s.handler, '__name__', '') == 'handle_trade_tick']
            assert len(matches) <= 1
            if matches:
                sub = matches[0]
                assert sub.priority == 0
                self.msgbus.unsubscribe(sub.topic, sub.handler)
                handlers.append(sub.handler)
                if len(handlers) == 1: self.msgbus.subscribe(TOPIC, receive, priority=0)
        Host.on_start = start_host
        start = 1785542400000000000
        def tick(i):
            ts = start + i * 1_000_000_000
            return TradeTick(instrument.id, instrument.make_price(68000 + (i % 41) - 20), instrument.make_qty(0.1), AggressorSide.SELLER if i % 2 else AggressorSide.BUYER, TradeId(str(i)), ts, ts)
        tape = [tick(i) for i in range(N + 1)]
        tape_sha = hashlib.sha256('\n'.join(str(t) for t in tape).encode()).hexdigest()
        for actor in actors: engine.add_actor(actor)
        engine.add_actor(BarSnapshotActor(registry, instrument.id))
        engine.add_strategy(strategy)
        engine.add_data([tape[0]])
        try:
            engine.run(streaming=True)
            owners = [h.__self__ for h in handlers]
            slots = [h._native_slot for h in owners]
            assert len(owners) == 25 and len({id(h) for h in owners}) == 25
            assert all(h in hosts for h in owners)
            index[0] = slots.index('extras')
            assert slots[index[0]:index[0]+3] == ['extras', 'velocity', 'level_rejection']
            extras = owners[index[0]]
            assert all(h._engine is extras._engine and h._registry is registry for h in owners[index[0]:index[0]+3])
            if verify:
                writes.clear()
                for key in counts: counts[key] = 0
            bus = hosts[0].msgbus
            t0 = time.perf_counter()
            for item in tape[1:]: bus.publish(TOPIC, item)
            elapsed = time.perf_counter() - t0
            if verify:
                state = pickle.loads(hosts[0]._engine.__getstate__())
                state_hash = hashlib.sha256(pickle.dumps(canonical(state))).hexdigest()
                write_hash = hashlib.sha256(pickle.dumps(writes)).hexdigest()
                assert counts['ticks'] == N and len(writes) > 0
                assert (counts['fusion'], counts['extraction']) == ((N, N) if lane == 'triple' else (0, 0))
                counts['vpin_bucket_writes'] = sum(1 for key, _ in writes if 'vpin_bucket_count' in str(key))
                counts['velocity_writes'] = sum(1 for key, _ in writes if 'velocity' in str(key).lower())
                assert counts['vpin_bucket_writes'] > 1 and counts['velocity_writes'] > 1
                if lane == 'triple': assert counts['delivery'] > 0
            else:
                state_hash = write_hash = None
        finally:
            Host.on_start = original_start
            engine.end()
    return {'lane': lane, 'verify': verify, 'elapsed_s': elapsed if not verify else None, 'ticks': N, 'tape_sha256': tape_sha, 'state_sha256': state_hash, 'writes_sha256': write_hash, 'write_count': len(writes), 'counts': counts, 'active_slots': slots}


def main():
    if len(sys.argv) == 4 and sys.argv[1] == '--child':
        print('RESULT ' + json.dumps(child(sys.argv[2], sys.argv[3] == 'verify'), sort_keys=True))
        return
    assert len(sys.argv) == 1
    assert DLL.is_file(), f'missing specified scratch DLL: {DLL}'
    assert hashlib.sha256(DLL.read_bytes()).hexdigest() == SHA
    def run(lane, mode):
        cmd = [sys.executable, '-B', str(Path(__file__).resolve()), '--child', lane, mode]
        p = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True)
        if p.returncode:
            raise RuntimeError(f'{cmd!r} exited {p.returncode}\nstdout:\n{p.stdout}\nstderr:\n{p.stderr}')
        lines = [line[7:] for line in p.stdout.splitlines() if line.startswith('RESULT ')]
        assert len(lines) == 1, (p.stdout, p.stderr)
        return json.loads(lines[0])
    a, b = run('ordinary', 'verify'), run('triple', 'verify')
    for key in ('tape_sha256', 'state_sha256', 'writes_sha256', 'write_count', 'active_slots'):
        assert a[key] == b[key], (key, a[key], b[key])
    runs = [run(lane, 'time') for lane in ('ordinary', 'triple', 'triple', 'ordinary')]
    assert all(r['tape_sha256'] == a['tape_sha256'] and r['active_slots'] == a['active_slots'] for r in runs)
    medians = {lane: statistics.median(r['elapsed_s'] for r in runs if r['lane'] == lane) for lane in ('ordinary', 'triple')}
    report = {'scope': 'synthetic full receiver only; no real API extrapolation', 'dll_sha256': SHA, 'verification': [a, b], 'runs': runs, 'medians_s': medians, 'timing_order': ['ordinary', 'triple', 'triple', 'ordinary']}
    import uuid
    destination = ROOT / 'results/rust_engine/engine_ab_runs' / ('full-receiver-triple-' + uuid.uuid4().hex + '.json')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('x', encoding='utf-8') as f: json.dump(report, f, indent=2, sort_keys=True)
    print('REPORT ' + str(destination))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == '__main__': main()
