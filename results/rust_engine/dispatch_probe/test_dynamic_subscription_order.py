"""Bounded real MessageBus dispatch experiment; no production receiver is enabled."""
from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId, TraderId
from nautilus_trader.model.objects import Price, Quantity

TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'


def tick(n):
    return TradeTick(InstrumentId.from_str('BTCUSDT-PERP.BINANCE'), Price.from_str('100.00'),
                     Quantity.from_str('1.000'), AggressorSide.BUYER, TradeId(str(n)), n, n)


def run(grouped, action, host_priority=2):
    bus = MessageBus(trader_id=TraderId('PROBE-001'), clock=TestClock())
    trace = []
    def observer(t):
        trace.append((str(t.trade_id), 'observer'))
    def b(t):
        trace.append((str(t.trade_id), 'B'))
    def a(t):
        trace.append((str(t.trade_id), 'A'))
        if str(t.trade_id) == '1':
            if action == 'subscribe':
                bus.subscribe(TOPIC, observer, priority=1)
            else:
                bus.unsubscribe(TOPIC, observer)
            bus.publish(TOPIC, tick(2))
    def group(t):
        a(t)
        b(t)
    if action == 'unsubscribe':
        bus.subscribe(TOPIC, observer, priority=1)
    bus.subscribe(TOPIC, group if grouped else a, priority=host_priority)
    if not grouped:
        bus.subscribe(TOPIC, b)
    bus.publish(TOPIC, tick(1))
    bus.publish(TOPIC, tick(3))
    return trace


def test_subscribe_counterexample():
    original, grouped = run(False, 'subscribe'), run(True, 'subscribe')
    assert original == [('1', 'A'), ('2', 'A'), ('2', 'observer'), ('2', 'B'),
                        ('1', 'B'), ('3', 'A'), ('3', 'observer'), ('3', 'B')]
    assert grouped == [('1', 'A'), ('2', 'A'), ('2', 'B'), ('2', 'observer'),
                       ('1', 'B'), ('3', 'A'), ('3', 'B'), ('3', 'observer')]
    # Negative control: claiming equivalence must detect the first lost ordering.
    assert original != grouped
    assert next(i for i, (a, b) in enumerate(zip(original, grouped)) if a != b) == 2


def test_equal_priority_hosts_bounded_control():
    for action in ('subscribe', 'unsubscribe'):
        assert run(False, action, host_priority=0) == run(True, action, host_priority=0)


def test_unsubscribe_trace():
    original, grouped = run(False, 'unsubscribe'), run(True, 'unsubscribe')
    assert original == [('1', 'A'), ('2', 'A'), ('2', 'B'), ('1', 'observer'),
                        ('1', 'B'), ('3', 'A'), ('3', 'B')]
    assert grouped == [('1', 'A'), ('2', 'A'), ('2', 'B'), ('1', 'B'),
                       ('1', 'observer'), ('3', 'A'), ('3', 'B')]
    assert original != grouped
