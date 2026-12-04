import json
import sys
from decimal import Decimal
from fnmatch import fnmatchcase

from count_trade_dispatch import summarize_pair_order

from nautilus_trader.common.component import MessageBus, TestClock as Clock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId, TraderId
from nautilus_trader.model.objects import Price, Quantity


def test_pair_order_and_interposed_callback():
    report = summarize_pair_order([
        ['other', 'extras', 'velocity'],
        ['extras', 'interposed', 'velocity'],
        ['unrelated'],
    ])
    assert report == {
        'observed_ticks': 2,
        'consecutive_occurrences': 1,
        'counterexample': ['extras', 'interposed', 'velocity'],
    }


def test_public_bus_nested_tick_receiver_order():
    bus = MessageBus(trader_id=TraderId('ORDER-PROBE-001'), clock=Clock())
    topic = 'data.trades.BINANCE.BTCUSDT-PERP'
    events = []

    def tick(identity, timestamp):
        return TradeTick(
            instrument_id=InstrumentId.from_str('BTCUSDT-PERP.BINANCE'),
            price=Price.from_str('100.00'), size=Quantity.from_str('0.01'),
            aggressor_side=AggressorSide.BUYER, trade_id=TradeId(identity),
            ts_event=timestamp, ts_init=timestamp,
        )

    outer, inner = tick('outer', 1), tick('inner', 2)
    nested = False

    def observer(name):
        def receive(value):
            nonlocal nested
            identity = str(value.trade_id)
            events.append((name, identity, 'enter'))
            if name == 'interposed' and identity == 'outer' and not nested:
                nested = True
                bus.publish(topic, inner)
            events.append((name, identity, 'exit'))
        return receive

    first, middle, second = (observer(name) for name in ('first', 'interposed', 'second'))
    bus.subscribe(topic=topic, handler=first, priority=30)
    bus.subscribe(topic=topic, handler=middle, priority=20)
    bus.subscribe(topic=topic, handler=second, priority=10)
    bus.publish(topic, outer)

    assert events == [
        ('first', 'outer', 'enter'), ('first', 'outer', 'exit'),
        ('interposed', 'outer', 'enter'),
        ('first', 'inner', 'enter'), ('first', 'inner', 'exit'),
        ('interposed', 'inner', 'enter'), ('interposed', 'inner', 'exit'),
        ('second', 'inner', 'enter'), ('second', 'inner', 'exit'),
        ('interposed', 'outer', 'exit'),
        ('second', 'outer', 'enter'), ('second', 'outer', 'exit'),
    ]
    outer_entries = [name for name, identity, phase in events
                     if identity == 'outer' and phase == 'enter']
    assert outer_entries == ['first', 'interposed', 'second']
    assert [name for name in outer_entries if name != 'interposed'] == ['first', 'second']


def test_builder_native_hosts_public_engine_subscriptions(tmp_path, monkeypatch):
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.registry.adapter import RegistryAdapter
    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import Venue
    from nautilus_trader.model.objects import Money

    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'extras,velocity')
    instrument = make_instrument()
    actors, _ = build_raw_actors_and_strategy(
        RegistryAdapter(), tmp_path, instrument.id, 1785542400000,
        str(tmp_path), BacktestConfig(strategy_file=''))
    hosts = [actor for actor in actors if isinstance(actor, NativeEngineActor)
             and actor._native_slot in ('extras', 'velocity')]
    assert {actor._native_slot for actor in hosts} == {'extras', 'velocity'}
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId('PAIR-PROBE-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                     account_type=AccountType.MARGIN, base_currency=USDT,
                     starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    for actor in hosts:
        engine.add_actor(actor)
    ticks = [TradeTick(instrument_id=instrument.id, price=instrument.make_price(68000),
                       size=instrument.make_qty(0.1), aggressor_side=AggressorSide.BUYER,
                       trade_id=TradeId(str(n)), ts_event=1785542400000000000 + n,
                       ts_init=1785542400000000000 + n) for n in (1, 2)]
    entries = []
    callback_code = NativeEngineActor.on_trade_tick.__code__
    def profile(frame, event, arg):
        if event == 'call' and frame.f_code is callback_code:
            entries.append((str(frame.f_locals['tick'].trade_id), frame.f_locals['self']._native_slot))
    try:
        engine.add_data(ticks)
        sys.setprofile(profile)
        try:
            engine.run(streaming=True)
        finally:
            sys.setprofile(None)
        bus = hosts[0].msgbus
        topic = 'data.trades.BINANCE.BTCUSDT-PERP'
        matching = [subscription for subscription in bus.subscriptions()
                    if fnmatchcase(topic, subscription.topic)]
        receivers = [(sub.topic, sub.handler.__self__._native_slot,
                      sub.handler.__name__, sub.priority) for sub in matching]
        assert receivers == [
            (topic, 'extras', 'handle_trade_tick', 0),
            (topic, 'velocity', 'handle_trade_tick', 0),
        ]
        assert entries == [('1', 'extras'), ('1', 'velocity'),
                           ('2', 'extras'), ('2', 'velocity')]
    finally:
        engine.end()


def test_full_cribado_subscriptions_and_pair_order(monkeypatch, capsys):
    import count_trade_dispatch as diagnostic
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    original_setprofile = sys.setprofile
    old_profile = sys.getprofile()
    snapshot = []
    first_tick = []
    observed_tick = [None]
    topic = 'data.trades.BINANCE.BTCUSDT-PERP'
    callback_code = NativeEngineActor.on_trade_tick.__code__

    def setprofile(profile):
        if profile is None or profile.__name__ != 'profile':
            return original_setprofile(profile)

        def combined(frame, event, arg):
            profile(frame, event, arg)
            if event != 'call' or frame.f_code is not callback_code:
                return
            actor, tick = frame.f_locals['self'], frame.f_locals['tick']
            if observed_tick[0] is None:
                observed_tick[0] = tick
                for sub in actor.msgbus.subscriptions():
                    if fnmatchcase(topic, sub.topic):
                        owner = getattr(sub.handler, '__self__', None)
                        snapshot.append((sub.topic, getattr(owner, '_native_slot', type(owner).__name__),
                                         getattr(sub.handler, '__name__', type(sub.handler).__name__), sub.priority))
            if tick is observed_tick[0]:
                first_tick.append(actor._native_slot)
        return original_setprofile(combined)

    monkeypatch.setattr(sys, 'setprofile', setprofile)
    monkeypatch.setattr(sys, 'argv', ['count_trade_dispatch.py', '--observe-pair-order'])
    try:
        diagnostic.main()
    finally:
        original_setprofile(old_profile)
    output = capsys.readouterr().out
    report = json.loads(output.split('DISPATCH_COUNTS ', 1)[1])
    receivers = [item[1] for item in snapshot]
    assert len(snapshot) == 26
    assert all(item[0] == topic and item[2] == 'handle_trade_tick' and item[3] == 0
               for item in snapshot)
    assert receivers[-1] == 'YAMLSignalStrategy'
    assert first_tick == receivers[:-1]
    extras, velocity = receivers.index('extras'), receivers.index('velocity')
    assert receivers[extras + 1:velocity] == []
    pair = report['pair_order']
    assert report['input_ticks'] == pair['observed_ticks'] == 1800
    assert pair['consecutive_occurrences'] == 1800
    assert pair['counterexample'] is None
