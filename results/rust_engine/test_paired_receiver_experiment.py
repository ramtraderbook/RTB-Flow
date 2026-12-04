"""Isolated public MessageBus experiment; not an integration or production switch."""
from decimal import Decimal
from fnmatch import fnmatchcase
import sys
import pickle

import pytest
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter

TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'


def run_pair(tmp_path, monkeypatch, paired, scenario, checkpoint=False):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'extras,velocity')
    instrument = make_instrument()
    registry = RegistryAdapter()
    actors, _ = build_raw_actors_and_strategy(
        registry, tmp_path, instrument.id, 1785542400000, str(tmp_path),
        BacktestConfig(strategy_file=''))
    hosts = [a for a in actors if isinstance(a, NativeEngineActor)
             and a._native_slot in ('extras', 'velocity')]
    assert [a._native_slot for a in hosts] == ['extras', 'velocity']
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId('PAIR-TEST-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                     account_type=AccountType.MARGIN, base_currency=USDT,
                     starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    deliveries, writes, observed, entries = [], [], [], []
    original_trade = NativeEngineActor.on_trade_tick
    if paired == 'closed':
        # Closed test constructor owns the complete subscriber set before start.
        original_start = NativeEngineActor.on_start
        def start(self):
            if self is not hosts[1]:
                original_start(self)
            # Velocity's entire on_start is its trade subscription.
        def forward(self, value):
            if self is hosts[0]:
                deliveries.append(('pair', str(value.trade_id)))
                original_trade(self, value)
                hosts[1].handle_trade_tick(value)
            else:
                original_trade(self, value)
        monkeypatch.setattr(NativeEngineActor, 'on_start', start)
        monkeypatch.setattr(NativeEngineActor, 'on_trade_tick', forward)
    for host in hosts:
        engine.add_actor(host)

    assert all(host._registry is registry for host in hosts)

    def tick(name, ns, size=0.1):
        value = TradeTick(instrument_id=instrument.id, price=instrument.make_price(68000),
                          size=instrument.make_qty(size), aggressor_side=AggressorSide.BUYER,
                          trade_id=TradeId(name), ts_event=ns, ts_init=ns)
        assert str(value.trade_id) == name
        return value

    start = 1785542400000000000
    engine.add_data([tick('warmup', start, 49.9)])
    engine.run(streaming=True)
    assert len(hosts[0]._bar_types) == 5
    if checkpoint:
        assert hosts[0]._engine is hosts[1]._engine
        before = hosts[0]._engine.__getstate__()
        restored = pickle.loads(pickle.dumps(hosts[0]._engine))
        assert restored.__getstate__() == before
        assert {'extras', 'velocity'} <= set(restored.checkpoint_slot_names())
        hosts[0]._engine = hosts[1]._engine = restored
    bus = hosts[0].msgbus
    bars = [s for s in bus.subscriptions()
            if getattr(s.handler, '__self__', None) is hosts[0]
            and getattr(s.handler, '__name__', '') == 'handle_bar']
    assert len(bars) == 5
    assert TOPIC == f'data.trades.{instrument.id.venue}.{instrument.id.symbol}'
    subs = [s for s in bus.subscriptions() if fnmatchcase(TOPIC, s.topic)]
    expected_subs = [('extras', 'handle_trade_tick')]
    if paired != 'closed':
        expected_subs.append(('velocity', 'handle_trade_tick'))
    assert [(s.handler.__self__._native_slot, s.handler.__name__) for s in subs] == expected_subs
    deliveries.clear()
    active = []
    nested = [False]
    original_set = registry.set
    code = original_trade.__code__
    old_profile = sys.getprofile()

    def profile(frame, event, arg):
        if frame.f_code is code:
            if event == 'call':
                active.append((frame.f_locals['self']._native_slot, str(frame.f_locals['tick'].trade_id)))
                entries.append(active[-1])
                if not paired:
                    deliveries.append(active[-1])
            elif event == 'return':
                active.pop()

    def write(key, value):
        writes.append((active[-1] if active else None, key, value))
        original_set(key, value)
        if active and active[-1] == ('extras', 'outer') and not nested[0]:
            nested[0] = True
            if scenario == 'error':
                raise ValueError('registry failure')
            if scenario == 'nested':
                bus.publish(TOPIC, tick('inner', start + 2_000_000_000))

    registry.set = write
    if paired is True:
        for sub in subs:
            bus.unsubscribe(topic=sub.topic, handler=sub.handler)
        def receive(value):
            deliveries.append(('pair', str(value.trade_id)))
            for host in hosts:
                host.handle_trade_tick(value)
        bus.subscribe(topic=TOPIC, handler=receive, priority=0)

    def observer(value):
        observed.append((str(value.trade_id), dict(registry._store)))
    bus.subscribe(topic=TOPIC, handler=observer, priority=0)
    error = None
    try:
        sys.setprofile(profile)
        try:
            bus.publish(TOPIC, tick('outer', start + 1_000_000_000))
        except ValueError as exc:
            error = (type(exc).__name__, str(exc))
    finally:
        sys.setprofile(old_profile)
        engine.end()
    return deliveries, writes, observed, error, nested[0], entries


@pytest.mark.parametrize('scenario', ['normal', 'nested', 'error'])
def test_paired_receiver_differential(tmp_path, monkeypatch, scenario):
    baseline = run_pair(tmp_path, monkeypatch, False, scenario)
    paired = run_pair(tmp_path, monkeypatch, True, scenario)
    expected_entries = ([('extras', 'outer'), ('extras', 'inner'), ('velocity', 'inner'),
                         ('velocity', 'outer')] if scenario == 'nested' else
                        [('extras', 'outer')] if scenario == 'error' else
                        [('extras', 'outer'), ('velocity', 'outer')])
    keys = ['vpin_value', 'vpin_bucket_count', 'vpin_current_bucket_fill',
            'vpin_imbalance', 'vpin_percentile', 'vpin_toxicity_active',
            'vpin_toxicity_level']
    for result in (baseline, paired):
        deliveries, writes, observed, error, triggered, entries = result
        assert entries == expected_entries
        assert triggered
        assert [item[1] for item in writes] == (keys[:1] if scenario == 'error' else keys)
        assert all(item[0] == ('extras', 'outer') for item in writes)
        assert writes[0] == (('extras', 'outer'), 'vpin_value', None)
        if scenario != 'error':
            assert writes[1] == (('extras', 'outer'), 'vpin_bucket_count', 1)
        assert [item[0] for item in observed] == (
            ['inner', 'outer'] if scenario == 'nested' else [] if scenario == 'error' else ['outer'])
        assert error == (('ValueError', 'registry failure') if scenario == 'error' else None)
    assert baseline[1:] == paired[1:]
    assert paired[0] == [('pair', 'outer')] + ([('pair', 'inner')] if scenario == 'nested' else [])
    assert baseline[0] == expected_entries
