"""Synthetic pre-start receiver fault probe; paired dispatch is test-only, not production activation."""
from collections import Counter
from decimal import Decimal
import json
import hashlib
import importlib.util
from importlib.machinery import ExtensionFileLoader
import os
from pathlib import Path
from types import SimpleNamespace
import pytest
from fnmatch import fnmatchcase
import pickle
import struct
import sys
import warnings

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
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.rust_engine_oracle.recorder import canonical

TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'


def encode(value):
    if type(value) is float:
        return ('float', struct.pack('>d', value).hex())
    if type(value) in (tuple, list):
        return (type(value).__name__, tuple(encode(v) for v in value))
    if type(value) is dict:
        return ('dict', tuple((encode(k), encode(v)) for k, v in value.items()))
    return canonical(value)


class ObserverFault(RuntimeError):
    pass


def run(root, monkeypatch, grouped, target=None, swallow=False, paired=False, count=False,
        scratch_class=None, experimental=False, triple=False):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
    instrument = make_instrument()
    registry = RegistryAdapter()
    events, handlers = [], []
    active = None
    phase = 'startup'
    target_writes = 0
    armed = target is not None
    original_set = registry.set
    def write(key, value):
        nonlocal target_writes, armed
        original_set(key, value)
        if phase != 'startup':
            events.append((phase, 'write', active, encode(key), encode(value)))
            if phase == 'fault' and target and (active, key) == target[:2]:
                target_writes += 1
                if armed and target_writes == target[2]:
                    armed = False
                    events.append((phase, 'raise', active))
                    raise ObserverFault('registry observer fault')
    registry.set = write
    # Override only the construction dependency, never the production loader or artifact.
    with monkeypatch.context() as construction:
        if scratch_class is not None:
            construction.setattr('backend_nautilus.indicators.native_engine_actor.load_native',
                                 lambda *_: SimpleNamespace(IndicatorEngine=scratch_class))
        actors, strategy = build_raw_actors_and_strategy(registry, root, instrument.id, 1785542400000, str(root), BacktestConfig(strategy_file=''), actor_plan=full_actor_plan(), cache_build=True)
    hosts = [a for a in actors if isinstance(a, NativeEngineActor)]
    assert len(hosts) == 27
    assert all(host._engine is hosts[0]._engine for host in hosts)
    host_ids = {id(h) for h in hosts}
    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('ERROR-PROBE-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN, base_currency=USDT, starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    start = 1785542400000000000
    def tick(name, offset, size=0.1):
        return TradeTick(instrument.id, instrument.make_price(68000), instrument.make_qty(size), AggressorSide.BUYER, TradeId(name), start + offset, start + offset)
    original_start = NativeEngineActor.on_start
    original_trade = NativeEngineActor.on_trade_tick
    def receive(value):
        nonlocal active
        if paired:
            assert grouped and not swallow
            owners = [h.__self__ for h in handlers]
            assert len(owners) == 25 and len({id(h) for h in owners}) == 25
            assert all(owner in hosts for owner in owners)
            assert owners == [host for host in hosts if host in owners]
            slots = [owner._native_slot for owner in owners]
            index = slots.index('extras')
            assert slots.count('extras') == slots.count('velocity') == 1
            assert slots[index + 1] == 'velocity'
            extras, velocity = owners[index:index + 2]
            assert extras._engine is velocity._engine and extras._registry is velocity._registry
            if triple:
                assert slots.count('level_rejection') == 1
                assert slots[index:index + 3] == ['extras', 'velocity', 'level_rejection']
                level = owners[index + 2]
                assert level._engine is extras._engine and level._registry is extras._registry
        else:
            index = -1
        i = 0
        while i < len(handlers):
            if i == index:
                previous = active
                active = 'extras'  # Tag real paired writes for the calibrated fault only.
                try:
                    if experimental:
                        def apply(slot, writes):
                            nonlocal active
                            active = slot
                            if phase in counts:
                                counts[phase]['reverse:delivery:' + slot] += 1
                            if slot == 'extras':
                                extras._apply_extras(writes)
                            else:
                                assert slot in ('velocity', 'level_rejection')
                                for key, item in writes:
                                    registry.set(key, item)
                        args = (value.ts_event, value.ts_init, float(value.price), float(value.size),
                                value.aggressor_side == AggressorSide.SELLER, value, apply)
                        if triple:
                            def extract_level(tick):
                                if phase in counts:
                                    counts[phase]['reverse:extraction'] += 1
                                return (tick.ts_event, float(tick.price), float(tick.size),
                                        tick.aggressor_side == AggressorSide.SELLER)
                            extras._engine.experimental_extras_velocity_level_rejection_dispatch(
                                *args, extract_level)
                        else:
                            extras._engine.experimental_extras_velocity_dispatch(*args)
                    else:
                        extras.on_paired_trade_tick(velocity, value)
                finally:
                    active = previous
                i += 3 if triple else 2
                continue
            handler = handlers[i]
            if swallow:
                try:
                    handler(value)
                except ObserverFault:
                    events.append((phase, 'swallowed'))
            else:
                handler(value)
            i += 1
    def start_host(self):
        original_start(self)
        if grouped:
            matches = [s for s in self.msgbus.subscriptions() if fnmatchcase(TOPIC, s.topic) and getattr(s.handler, '__self__', None) is self and getattr(s.handler, '__name__', '') == 'handle_trade_tick']
            assert len(matches) <= 1
            if matches:
                sub = matches[0]
                assert sub.priority == 0
                self.msgbus.unsubscribe(sub.topic, sub.handler)
                handlers.append(sub.handler)
                if len(handlers) == 1:
                    self.msgbus.subscribe(TOPIC, receive, priority=0)
    def trade(self, value):
        nonlocal active
        previous = active
        active = self._native_slot
        if phase != 'startup':
            events.append((phase, 'host', active))
        try:
            return original_trade(self, value)
        finally:
            active = previous
    strategy_code = type(strategy).on_trade_tick.__code__
    counts = {name: Counter() for name in ('fault', 'next')}
    observable = []
    def profile(frame, event, arg):
        if event == 'call' and frame.f_code is strategy_code and phase != 'startup':
            events.append((phase, 'strategy'))
        if not count:
            return
        if (event == 'c_call' and isinstance(getattr(arg, '__self__', None), scratch_class or IndicatorEngine)
                and arg.__self__ is hosts[0]._engine):
            method = getattr(arg, '__name__', '?')
            if phase == 'startup':
                observable.append(method)
            elif phase in counts:
                parent = frame
                while parent is not None and parent.f_code is not receive.__code__:
                    parent = parent.f_back
                if parent is not None:
                    counts[phase]['native:' + method] += 1
        elif event == 'call' and phase in counts:
            if frame.f_code is receive.__code__:
                counts[phase]['receiver'] += 1
            elif frame.f_code is trade.__code__:
                counts[phase]['callback:' + frame.f_locals['self']._native_slot] += 1
            elif frame.f_code is NativeEngineActor.on_paired_trade_tick.__code__:
                counts[phase]['paired'] += 1
    old = sys.getprofile()
    def snapshot():
        return (encode(dict(registry._store)), encode(pickle.loads(hosts[0]._engine.__getstate__())))
    with monkeypatch.context() as patch:
        patch.setattr(NativeEngineActor, 'on_start', start_host)
        patch.setattr(NativeEngineActor, 'on_trade_tick', trade)
        for actor in actors: engine.add_actor(actor)
        engine.add_actor(BarSnapshotActor(registry, instrument.id))
        engine.add_strategy(strategy)
        engine.add_data([tick('warmup', 0, 49.9)])
        try:
            engine.run(streaming=True)
            bus = hosts[0].msgbus
            subs = [s for s in bus.subscriptions() if fnmatchcase(TOPIC, s.topic)]
            host_subs = [s for s in subs if id(getattr(s.handler, '__self__', None)) in host_ids and getattr(s.handler, '__name__', '') == 'handle_trade_tick']
            active_hosts = [h.__self__ for h in handlers] if grouped else [s.handler.__self__ for s in host_subs]
            assert len(active_hosts) == 25 and all(s.priority == 0 for s in subs)
            if count:
                sys.setprofile(profile)
                try:
                    hosts[0]._engine.key_table()
                finally:
                    sys.setprofile(old)
                assert 'key_table' in observable, 'PyO3 c_call profiling unavailable'
            phase = 'fault'
            sys.setprofile(profile)
            try:
                bus.publish(TOPIC, tick('fault', 1_000_000_000))
                outcome = ('returned',)
            except Exception as exc:
                outcome = (type(exc).__module__, type(exc).__qualname__, str(exc))
            sys.setprofile(old)
            after_fault = snapshot()
            phase = 'next'
            sys.setprofile(profile)
            try:
                bus.publish(TOPIC, tick('next', 2_000_000_000))
                next_outcome = ('returned',)
            except Exception as exc:
                next_outcome = (type(exc).__module__, type(exc).__qualname__, str(exc))
            sys.setprofile(old)
            after_next = snapshot()
        finally:
            sys.setprofile(old)
            engine.end()
    if target:
        assert target_writes >= target[2] and not armed, (target, target_writes, [e[:4] for e in events if e[0] == 'fault'])
    result = (events, outcome, after_fault, next_outcome, after_next)
    return result + (counts,) if count else result


def test_full_receiver_error_prefix(tmp_path, monkeypatch):
    calibration = run(tmp_path, monkeypatch, False)
    writes = [(e[2], e[3]) for e in calibration[0] if e[:2] == ('fault', 'write')]
    expected = ['vpin_value', 'vpin_bucket_count', 'vpin_current_bucket_fill',
                'vpin_imbalance', 'vpin_percentile', 'vpin_toxicity_active',
                'vpin_toxicity_level']
    extras = [key for host, key in writes if host == 'extras']
    assert extras == [encode(key) for key in expected], writes
    target = ('extras', 'vpin_bucket_count', 1)
    original = run(tmp_path, monkeypatch, False, target)
    grouped = run(tmp_path, monkeypatch, True, target)
    swallowed = run(tmp_path, monkeypatch, True, target, swallow=True)
    assert original[1][1:] == ('ObserverFault', 'registry observer fault')
    assert swallowed[1] == ('returned',)
    assert original[2] != swallowed[2]
    assert any(e[:2] == ('fault', 'swallowed') for e in swallowed[0])
    assert original == grouped


def test_paired_full_receiver_preserves_public_effects(tmp_path, monkeypatch):
    calls = []
    real_pair = NativeEngineActor.on_paired_trade_tick

    def spy(self, velocity, value):
        calls.append((self, velocity))
        return real_pair(self, velocity, value)

    monkeypatch.setattr(NativeEngineActor, 'on_paired_trade_tick', spy)
    target = ('extras', 'vpin_bucket_count', 1)
    ordinary = run(tmp_path, monkeypatch, True, target)
    fused = run(tmp_path, monkeypatch, True, target, paired=True)
    assert calls, 'full receiver never invoked the paired method'

    def public_events(events):
        return [(e[0], e[1], *e[3:]) for e in events if e[1] == 'write']

    assert public_events(fused[0]) == public_events(ordinary[0])
    assert fused[1:] == ordinary[1:]


def test_fault_free_dispatch_counts(tmp_path, monkeypatch):
    ordinary = run(tmp_path, monkeypatch, True, count=True)
    fused = run(tmp_path, monkeypatch, True, paired=True, count=True)
    def public_events(events):
        return [(e[0], e[1], *e[3:]) for e in events if e[1] == 'write']
    # Compare public effects and complete snapshots before interpreting counters.
    assert public_events(ordinary[0]) == public_events(fused[0])
    assert ordinary[1:5] == fused[1:5]
    assert ordinary[1] == ordinary[3] == ('returned',)

    def native_total(counter):
        return sum(v for k, v in counter.items() if k.startswith('native:'))

    def assert_fused_reduction(baseline, candidate):
        assert native_total(candidate['next']) < native_total(baseline['next'])
        assert candidate['next']['native:extras_velocity_begin'] > 0
        assert candidate['fault']['native:extras_velocity_finish'] > 0

    # RED control: a second ordinary loop must fail the fusion assertion.
    import pytest
    with pytest.raises(AssertionError):
        assert_fused_reduction(ordinary[5], ordinary[5])
    assert_fused_reduction(ordinary[5], fused[5])
    for phase in ('fault', 'next'):
        a, b = ordinary[5][phase], fused[5][phase]
        assert a['receiver'] == b['receiver'] == 1
        assert a['native:extras_on_trade'] > 0 and a['native:velocity_on_trade'] > 0
        assert b['native:extras_velocity_begin'] > 0 and b['paired'] == 1
        assert a['callback:extras'] == a['callback:velocity'] == 1
        assert b['callback:extras'] == b['callback:velocity'] == 0
    report = {name: {phase: {'counts': dict(sorted(counter.items())),
                              'native_total': native_total(counter)}
                     for phase, counter in result[5].items()}
              for name, result in [('ordinary', ordinary), ('paired', fused)]}
    assert [native_total(ordinary[5][p]) for p in ('fault', 'next')] == [25, 25]
    assert [native_total(fused[5][p]) for p in ('fault', 'next')] == [25, 24]
    print('FAULT_FREE_DISPATCH_COUNTS ' + json.dumps(report, sort_keys=True))


@pytest.mark.skipif(os.environ.get('SHARED_DISPATCH_TEST') != '1', reason='isolated scratch engine opt-in')
def test_scratch_shared_full_receiver(tmp_path, monkeypatch):
    """Parent: set SHARED_DISPATCH_TEST=1, SHARED_DISPATCH_PYD to the scratch
    DLL, and SHARED_DISPATCH_SHA256 to its SHA; run the file's normal pytest command.
    Use a fresh process: the production module is not replaced in the loader.
    """
    path = Path(os.environ['SHARED_DISPATCH_PYD']).resolve(strict=True)
    expected = os.environ['SHARED_DISPATCH_SHA256'].lower()
    assert len(expected) == 64 and hashlib.sha256(path.read_bytes()).hexdigest() == expected
    loader = ExtensionFileLoader('rtb_indicator_engine', str(path))
    spec = importlib.util.spec_from_file_location(loader.name, path, loader=loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    cls = module.IndicatorEngine
    method = 'experimental_extras_velocity_level_rejection_dispatch'
    assert hasattr(cls, method), 'scratch method table lacks three-slot experimental dispatch'
    def public(result):
        return [(e[0], e[1], *e[3:]) for e in result[0] if e[1] in ('write', 'strategy', 'raise')]
    for target in (None, ('extras', 'vpin_bucket_count', 1)):
        baseline = run(tmp_path, monkeypatch, True, target, count=True, scratch_class=cls)
        candidate = run(tmp_path, monkeypatch, True, target, paired=True, count=True,
                        scratch_class=cls, experimental=True, triple=True)
        assert public(baseline) and public(candidate) == public(baseline)
        assert candidate[1:5] == baseline[1:5]
        if target:
            assert baseline[1][1:] == ('ObserverFault', 'registry observer fault')
            assert baseline[3] == ('returned',)
        else:
            assert baseline[1] == baseline[3] == ('returned',)
        for phase in ('fault', 'next'):
            a, b = baseline[5][phase], candidate[5][phase]
            assert any(event[0] == phase for event in public(candidate))
            assert a['receiver'] == b['receiver'] == 1
            assert a['native:extras_on_trade'] == 1
            assert a['native:velocity_on_trade'] == (0 if target and phase == 'fault' else 1)
            def assert_triple(counter):
                assert counter['native:' + method] == 1
                assert not any(counter['native:' + name] for name in
                               ('extras_on_trade', 'velocity_on_trade', 'level_rejection_on_trade'))
                assert all(counter['callback:' + name] == 0 for name in
                           ('extras', 'velocity', 'level_rejection'))
            with pytest.raises(AssertionError):
                assert_triple(a)  # Unfused receiver is the RED control.
            assert_triple(b)
            interrupted = bool(target and phase == 'fault')
            assert a['native:level_rejection_on_trade'] == (0 if interrupted else 1)
            assert b['reverse:extraction'] == (0 if interrupted else 1)
            baseline_total = sum(v for k, v in a.items() if k.startswith('native:'))
            candidate_total = sum(v for k, v in b.items() if k.startswith('native:'))
            assert candidate_total == baseline_total - (0 if interrupted else 2)
            warnings.warn('SCRATCH_DISPATCH_COUNTS ' + repr((target, phase)) + ' ' + json.dumps({
                'original_native_total': baseline_total, 'triple_native_total': candidate_total,
                'original': dict(sorted(a.items())), 'triple': dict(sorted(b.items()))}, sort_keys=True))
