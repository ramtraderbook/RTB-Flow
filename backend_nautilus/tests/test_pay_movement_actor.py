import pytest
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.pay_movement_actor import PayMovementActor
from backend_nautilus.registry.adapter import RegistryAdapter

ID = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')
OTHER = InstrumentId.from_str('ETHUSDT-PERP.BINANCE')
KEYS = ('pay_up_detected', 'pay_up_last', 'pay_up_count_5m',
        'pay_down_detected', 'pay_down_last', 'pay_down_count_5m',
        'pay_movement_direction')


def book(ms, bids, asks=((2000, 1),), instrument=ID, gap=False, no_data=False):
    return RawL2Snapshot(instrument_id=instrument, bid_prices=[p for p, q in bids],
        bid_qtys=[q for p, q in bids], ask_prices=[p for p, q in asks],
        ask_qtys=[q for p, q in asks], gap=gap, no_data=no_data,
        ts_event=ms * 1000000, ts_init=ms * 1000000)


def tick(ms, price='1000', qty='1', side=AggressorSide.SELLER, instrument=ID):
    return TradeTick(instrument, Price.from_str(price), Quantity.from_str(qty), side,
                     TradeId(str(ms)), ms * 1000000, ms * 1000000)


def setup(max_trades=10000):
    registry = RegistryAdapter()
    return PayMovementActor(registry, ID, max_trades=max_trades), registry


def values(registry):
    return {key: registry.get(key) for key in KEYS}


def test_pay_up_public_output_and_expiry():
    actor, reg = setup()
    actor.on_data(book(1000, ((1000, 2),)))
    assert values(reg) == dict.fromkeys(KEYS)
    actor.on_data(book(1100, ((1000, 1), (1010, 1))))
    assert values(reg) == {'pay_up_detected': True,
        'pay_up_last': {'pull_price': 1000, 'stack_price': 1010, 'qty': 1, 'timestamp': 1.1},
        'pay_up_count_5m': 1, 'pay_down_detected': False, 'pay_down_last': None,
        'pay_down_count_5m': 0, 'pay_movement_direction': 'BULLISH'}
    actor.on_data(book(61100, ((1000, 1), (1010, 1))))
    assert reg.get('pay_up_detected') is True
    actor.on_data(book(61101, ((1000, 1), (1010, 1))))
    assert reg.get('pay_up_last') is None and reg.get('pay_up_count_5m') == 1
    actor.on_data(book(301100, ((1000, 1), (1010, 1))))
    assert reg.get('pay_up_count_5m') == 1
    actor.on_data(book(301101, ((1000, 1), (1010, 1))))
    assert reg.get('pay_up_count_5m') == 0
    assert reg.get('pay_movement_direction') == 'NEUTRAL'


@pytest.mark.parametrize('distance,qty,expected', [(9, 1, False), (10, 1, True),
    (200, 1, True), (10, 1.3, False), (201, 1, False), (10, 1.31, False), (10, 0.99, False)])
def test_price_and_quantity_boundaries(distance, qty, expected):
    actor, reg = setup()
    actor.on_data(book(1000, ((1000, 2),)))
    actor.on_data(book(1100, ((1000, 1), (1000 + distance, qty))))
    assert reg.get('pay_up_detected') is expected


def test_exact_thirty_percent_tolerance():
    actor, reg = setup()
    actor.on_data(book(1000, ((1000, 20),)))
    actor.on_data(book(1100, ((1000, 10), (1010, 13))))
    assert reg.get('pay_up_detected') is True


def test_pay_down_and_tie_direction():
    actor, reg = setup()
    actor.on_data(book(1000, ((1000, 2),), ((2000, 2),)))
    actor.on_data(book(1100, ((1000, 1), (1010, 1)), ((2000, 1), (1990, 1))))
    assert reg.get('pay_down_last') == {'pull_price': 2000, 'stack_price': 1990,
                                        'qty': 1, 'timestamp': 1.1}
    assert reg.get('pay_down_detected') is True
    assert reg.get('pay_movement_direction') == 'BULLISH'


@pytest.mark.parametrize('delay,expected', [(200, True), (201, False)])
def test_pull_precedes_stack_and_window(delay, expected):
    actor, reg = setup()
    actor.on_data(book(1000, ((1000, 2),)))
    actor.on_data(book(1100, ((1000, 1),)))
    actor.on_data(book(1100 + delay, ((1000, 1), (1010, 1))))
    assert reg.get('pay_up_detected') is expected
    actor, reg = setup()
    actor.on_data(book(1000, ((1000, 2),)))
    actor.on_data(book(1100, ((1000, 2), (1010, 1))))
    actor.on_data(book(1200, ((1000, 1), (1010, 1))))
    assert reg.get('pay_up_detected') is False


def test_duplicate_distance_and_time():
    actor, reg = setup()
    actor.on_data(book(1000, ((1000, 4),)))
    actor.on_data(book(1100, ((1000, 3), (1010, 1))))
    actor.on_data(book(6000, ((1000, 2), (1010, 2))))
    assert reg.get('pay_up_count_5m') == 1
    actor.on_data(book(6100, ((1000, 1), (1010, 3))))
    assert reg.get('pay_up_count_5m') == 2
    actor.on_data(book(6200, ((1000, 1), (1100, 2))))
    actor.on_data(book(6300, ((1000, 1), (1100, 1), (1110, 1))))
    assert reg.get('pay_up_count_5m') == 3


@pytest.mark.parametrize('side,price,expected', [(AggressorSide.SELLER, '1000', False),
    (AggressorSide.BUYER, '1000', True), (AggressorSide.SELLER, '999', True)])
def test_trade_attribution(side, price, expected):
    actor, reg = setup()
    actor.on_data(book(1000, ((1000, 2),)))
    actor.on_trade_tick(tick(1050, price=price, side=side))
    actor.on_data(book(1100, ((1000, 1), (1010, 1))))
    assert reg.get('pay_up_detected') is expected


@pytest.mark.parametrize('kind', ['gap', 'no_data', 'invalid', 'overflow', 'trade'])
def test_discontinuity_and_reseed(kind):
    actor, reg = setup(max_trades=1)
    reg.set('sat_on_bid', 'preserve')
    actor.on_data(book(1000, ((1000, 2),)))
    actor.on_data(book(1100, ((1000, 1), (1010, 1))))
    assert reg.get('pay_up_detected') is True
    if kind == 'trade':
        actor.on_trade_tick(tick(1150, side=AggressorSide.NO_AGGRESSOR))
    else:
        if kind == 'overflow':
            actor.on_trade_tick(tick(1150))
            actor.on_trade_tick(tick(1151))
        actor.on_data(book(1200, ((2100, 1),) if kind == 'invalid' else ((1000, 1),),
                           gap=kind == 'gap', no_data=kind == 'no_data'))
    assert values(reg) == dict.fromkeys(KEYS)
    assert reg.get('sat_on_bid') == 'preserve'
    actor.on_data(book(1300, ((1000, 2),)))
    assert values(reg) == dict.fromkeys(KEYS)
    actor.on_data(book(1400, ((1000, 2),)))
    assert reg.get('pay_up_detected') is False


def test_foreign_instruments_and_lifecycle():
    calls = []
    class Probe(PayMovementActor):
        def subscribe_data(self, data_type, **kw): calls.append(('data+', data_type.type, kw['instrument_id']))
        def subscribe_trade_ticks(self, instrument): calls.append(('tick+', instrument))
        def unsubscribe_data(self, data_type, **kw): calls.append(('data-', data_type.type, kw['instrument_id']))
        def unsubscribe_trade_ticks(self, instrument): calls.append(('tick-', instrument))
    reg = RegistryAdapter()
    actor = Probe(reg, ID)
    actor.on_start()
    actor.on_data(book(1000, ((1000, 2),)))
    actor.on_trade_tick(tick(1050, instrument=OTHER))
    actor.on_data(book(1100, ((1000, 1), (1010, 1))))
    before = values(reg)
    actor.on_data(book(1200, ((1000, 1),), instrument=OTHER, gap=True))
    assert values(reg) == before
    actor.on_stop()
    assert values(reg) == dict.fromkeys(KEYS)
    assert calls == [('data+', RawL2Snapshot, ID), ('tick+', ID),
                     ('data-', RawL2Snapshot, ID), ('tick-', ID)]


@pytest.mark.parametrize('side', ['bid', 'ask'])
@pytest.mark.parametrize('distance,delay,pull,stack,detected', [
    (9, 200, 10, 10, False), (10, 200, 10, 7, True),
    (200, 199, 10, 13, True), (201, 200, 10, 10, False),
    (10, 201, 10, 10, False), (10, 100, 10, 6.99, False),
    (10, 100, 10, 13.01, False), (10, 100, 0.99, 1, False),
    (10, 100, 1, 1, True),
])
def test_mirrored_named_boundaries_full_public_output(side, distance, delay, pull, stack, detected):
    actor, reg = setup()
    bids, asks = [(1000, 2 * pull)], [(2000, 2 * pull)]
    actor.on_data(book(1000, bids, asks))
    target = bids if side == 'bid' else asks
    price = target[0][0]
    target[0] = (price, pull)
    actor.on_data(book(1100, bids, asks))
    stack_price = price + (distance if side == 'bid' else -distance)
    target.append((stack_price, stack))
    actor.on_data(book(1100 + delay, bids, asks))
    up = detected and side == 'bid'
    down = detected and side == 'ask'
    last = dict(pull_price=price, stack_price=stack_price, qty=pull,
                timestamp=(1100 + delay) / 1000)
    assert values(reg) == dict(zip(KEYS, (
        up, last if up else None, int(up), down, last if down else None, int(down),
        'BULLISH' if up else 'BEARISH' if down else 'NEUTRAL')))


@pytest.mark.parametrize('pull_side,stack_side,stack_price', [
    ('bid', 'ask', 1010), ('ask', 'bid', 1990),
    ('bid', 'bid', 990), ('ask', 'ask', 2010),
])
def test_opposite_side_or_wrong_direction_does_not_pair(pull_side, stack_side, stack_price):
    actor, reg = setup()
    bids, asks = [(1000, 2)], [(2000, 2)]
    actor.on_data(book(1000, bids, asks))
    target = bids if pull_side == 'bid' else asks
    target[0] = (target[0][0], 1)
    (bids if stack_side == 'bid' else asks).append((stack_price, 1))
    actor.on_data(book(1100, bids, asks))
    assert values(reg) == dict(zip(KEYS, (False, None, 0, False, None, 0, 'NEUTRAL')))


@pytest.mark.parametrize('buffer', ['pulls', 'stacks'])
def test_recent_change_capacity_evicts_oldest_via_callbacks(buffer):
    actor, reg = setup()
    extra = [(5000 + i * 1000, 2) for i in range(100)]
    seed = [(1000, 2)] + (extra if buffer == 'pulls' else [(4990, 2)])
    actor.on_data(book(1000, seed, ((1000000, 1),)))
    current = [(1000, 1)] + [(p, 1) for p, _ in extra]
    if buffer == 'stacks':
        current += [(4990, 1), (1010, 1)]
    actor.on_data(book(1100, current, ((1000000, 1),)))
    if buffer == 'pulls':
        current.append((1010, 1))
        actor.on_data(book(1200, current, ((1000000, 1),)))
        assert reg.get('pay_up_count_5m') == 0
        current.append((5010, 1))
        actor.on_data(book(1300, current, ((1000000, 1),)))
        last = dict(pull_price=5000, stack_price=5010, qty=1, timestamp=1.3)
    else:
        last = dict(pull_price=4990, stack_price=5000, qty=1, timestamp=1.1)
    assert values(reg) == dict(zip(KEYS, (True, last, 1, False, None, 0, 'BULLISH')))


def test_event_capacity_and_five_minute_eviction_via_callbacks():
    actor, reg = setup()
    levels = {1000 + i * 1000: 2 for i in range(501)}
    actor.on_data(book(1000, tuple(levels.items()), ((1000000, 1),)))
    for batch, start in enumerate(range(0, 501, 100)):
        for i in range(start, min(start + 100, 501)):
            price = 1000 + i * 1000
            levels[price], levels[price + 10] = 1, 1
        actor.on_data(book(1100 + batch * 300, tuple(levels.items()), ((1000000, 1),)))
    assert values(reg) == dict(zip(KEYS, (True, dict(pull_price=501000,
        stack_price=501010, qty=1, timestamp=2.6), 500, False, None, 0, 'BULLISH')))
    for ms, count in [(301100, 500), (301101, 401), (303000, 0)]:
        actor.on_data(book(ms, tuple(levels.items()), ((1000000, 1),)))
        assert values(reg) == dict(zip(KEYS, (False, None, count, False, None, 0, 'NEUTRAL')))


def test_trade_callback_serializes_with_snapshot(monkeypatch):
    from threading import Event, Thread
    from backend_nautilus.indicators.depth.raw_book_tracker import RawBookTracker
    entered, release, started, done = Event(), Event(), Event(), Event()
    original = RawBookTracker.process_snapshot
    def paused(self, *args, **kwargs):
        entered.set()
        assert release.wait(2)
        return original(self, *args, **kwargs)
    actor, reg = setup()
    actor.on_data(book(1000, ((1000, 2),)))
    monkeypatch.setattr(RawBookTracker, 'process_snapshot', paused)
    worker = Thread(target=actor.on_data, args=(book(1100, ((1000, 2),)),))
    def deliver():
        started.set()
        actor.on_trade_tick(tick(1150))
        done.set()
    trader = Thread(target=deliver)
    worker.start()
    try:
        assert entered.wait(2)
        trader.start()
        assert started.wait(2)
        assert not done.wait(0.1)
    finally:
        release.set()
        worker.join(2)
        if trader.ident is not None: trader.join(2)
    assert not worker.is_alive() and not trader.is_alive() and done.is_set()
    actor.on_data(book(1200, ((1000, 1), (1010, 1))))
    assert values(reg) == dict(zip(KEYS, (False, None, 0, False, None, 0, 'NEUTRAL')))
