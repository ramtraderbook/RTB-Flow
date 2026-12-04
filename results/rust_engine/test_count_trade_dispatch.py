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
