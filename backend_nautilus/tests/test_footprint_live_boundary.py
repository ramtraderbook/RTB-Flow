"""Live delivery of next-period trades before the closing bar."""
from types import SimpleNamespace
import logging
import pytest
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId
from backend_nautilus.indicators.orderflow import footprint, footprint_actor as fa
from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

@pytest.fixture
def hostile_parent_logging():
    parent = logging.getLogger('backend_nautilus')
    level, propagate = parent.level, parent.propagate
    parent.setLevel(logging.CRITICAL)
    parent.propagate = False
    try:
        yield
    finally:
        parent.setLevel(level)
        parent.propagate = propagate

@pytest.fixture
def footprint_logs(caplog, hostile_parent_logging):
    logger = footprint.logger
    level, propagate, disabled = logger.level, logger.propagate, logging.root.manager.disable
    logging.disable(logging.NOTSET)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(caplog.handler)
    try:
        yield caplog
    finally:
        logger.removeHandler(caplog.handler)
        logger.setLevel(level)
        logger.propagate = propagate
        logging.disable(disabled)

START = 1767312000000
END = START + 300000

class Actor:
    on_trade_tick = fa.FootprintActor.on_trade_tick
    on_bar = fa.FootprintActor.on_bar
    _open_all_periods = fa.FootprintActor._open_all_periods
    _publish_live_indicators = fa.FootprintActor._publish_live_indicators
    def __init__(self, cls):
        self._calc = cls()
        self._registry = RegistryAdapter()
        self._replay_start_ms = START
        self._last_live_publish_ts_ms = -1000
        self._open_all_periods(START)
    def publish_data(self, *args):
        pass

def tick(ts, price=95000):
    return SimpleNamespace(trade_id='x', ts_event=ts*1000000, price=price, size=1, aggressor_side=AggressorSide.BUYER)

def bar(end, tf='5m'):
    bt = fa._make_bar_type_agg(InstrumentId.from_str(fa.INSTRUMENT_ID_STR), tf)
    return SimpleNamespace(bar_type=bt, ts_event=end*1000000, ts_init=end*1000000, close=95000)

@pytest.mark.parametrize('cls', [FootprintCalculator, fa.NativeFootprintCalculator])
@pytest.mark.parametrize('count', [1, 6])
def test_early_trades(cls, count, caplog):
    live, replay = Actor(cls), Actor(cls)
    with caplog.at_level(logging.ERROR):
        for i in range(count):
            live.on_trade_tick(tick(END + 1 + i, 95000 + 10*i))
        live.on_bar(bar(END))
        replay.on_bar(bar(END))
        for i in range(count):
            replay.on_trade_tick(tick(END + 1 + i, 95000 + 10*i))
    assert not caplog.records
    assert live._calc.get_live_indicators('5m') == replay._calc.get_live_indicators('5m')
    assert live._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == count
    assert live._registry._store == replay._registry._store

@pytest.mark.parametrize('cls', [FootprintCalculator, fa.NativeFootprintCalculator])
def test_boundary_preserves_existing_order(cls):
    before, after = Actor(cls), Actor(cls)
    before.on_trade_tick(tick(END))
    before.on_bar(bar(END))
    after.on_bar(bar(END))
    after.on_trade_tick(tick(END))
    assert before._calc.get_all_indicators('5m')['footprint_profile_5m'][0]['trade_count'] == 1
    assert before._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == 0
    assert after._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == 1

@pytest.mark.parametrize('cls', [FootprintCalculator, fa.NativeFootprintCalculator])
def test_skipped_bar_and_checkpoint(cls):
    import io
    from backend_nautilus.backtest import state_checkpoint as ckpt
    live, replay = Actor(cls), Actor(cls)
    live.on_trade_tick(tick(END + 300001))
    buf = io.BytesIO()
    ckpt._Pickler(buf, registry=live._registry, actors=[], snapper=object()).dump(live._calc)
    buf.seek(0)
    live._calc = ckpt._Unpickler(buf, registry=live._registry, actors=[], snapper=None).load()
    live.on_bar(bar(END))
    assert live._calc._pending_count == 1
    live.on_bar(bar(END + 300000))
    replay.on_bar(bar(END))
    replay.on_bar(bar(END + 300000))
    replay.on_trade_tick(tick(END + 300001))
    assert not live._calc._pending_count
    assert live._registry._store == replay._registry._store
    assert live._calc.get_live_indicators('5m') == replay._calc.get_live_indicators('5m')


@pytest.mark.parametrize('cls', [FootprintCalculator, fa.NativeFootprintCalculator])
def test_delayed_long_timeframe_does_not_discard_short_timeframe(cls, caplog):
    actor = Actor(cls)
    ts = START + 900001
    actor.on_trade_tick(tick(ts))
    for end in (START + 300000, START + 600000, START + 900000):
        actor.on_bar(bar(end))
    with caplog.at_level(logging.ERROR):
        actor.on_bar(bar(START + 900000, '15m'))
    assert not caplog.records
    for tf in ('5m', '15m'):
        assert actor._calc.get_live_indicators(tf)[f'footprint_live_trade_count_{tf}'] == 1


def test_backtest_empty_period_discards_next_trade(footprint_logs):
    caplog = footprint_logs
    actor = Actor(FootprintCalculator)
    actor.on_trade_tick(tick(START + 1))
    actor.on_bar(bar(END))
    # No bar is generated for the empty [END, END+300000] period.
    with caplog.at_level(logging.ERROR):
        actor.on_trade_tick(tick(END + 300001))
    assert actor._calc._pending_count == 1
    assert actor._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == 0
    assert actor._calc.get_live_indicators('1h')['footprint_live_trade_count_1h'] == 2
    with caplog.at_level(logging.ERROR):
        actor.on_bar(bar(END + 600000))
    assert not any('descartado' in record.message for record in caplog.records)
    assert actor._calc.get_all_indicators('5m')['footprint_profile_5m'][0]['trade_count'] == 1
    assert actor._calc._pending_count == 0


@pytest.mark.parametrize('cls', [FootprintCalculator, fa.NativeFootprintCalculator])
def test_missing_long_bar_flushes_before_next_short_bar(cls, footprint_logs):
    caplog = footprint_logs
    live, replay = Actor(cls), Actor(cls)
    ts = START + 900001
    live.on_trade_tick(tick(ts))
    for end in (START + 300000, START + 600000, START + 900000):
        live.on_bar(bar(end))
        replay.on_bar(bar(end))
    with caplog.at_level(logging.ERROR):
        live.on_bar(bar(START + 1200000))
    live_logs = [r.message for r in caplog.records]
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        replay.on_trade_tick(tick(ts))
        replay.on_bar(bar(START + 1200000))
    assert live_logs == [r.message for r in caplog.records]
    assert live_logs == []
    assert live._calc.get_live_indicators('15m')['footprint_live_trade_count_15m'] == 1
    assert replay._calc.get_live_indicators('15m')['footprint_live_trade_count_15m'] == 1
    assert live._calc._pending_count == replay._calc._pending_count == 0
    assert live._calc.get_all_indicators('5m')['footprint_profile_5m'][0]['trade_count'] == 1
    assert live._registry._store == replay._registry._store


@pytest.mark.parametrize('cls', [FootprintCalculator, fa.NativeFootprintCalculator])
def test_held_trades_order_and_multiframe_registry_parity(cls):
    live, replay = Actor(cls), Actor(cls)
    trades = [tick(START + 900001 + i * 1000, 95000 + i * 10) for i in range(12)]
    for trade in trades:
        live.on_trade_tick(trade)
    for end in (START + 300000, START + 600000, START + 900000):
        live.on_bar(bar(end))
        replay.on_bar(bar(end))
    live.on_bar(bar(START + 900000, '15m'))
    replay.on_bar(bar(START + 900000, '15m'))
    for trade in trades:
        replay.on_trade_tick(trade)
    assert not live._calc._pending_count
    assert live._calc._check_counter == replay._calc._check_counter
    for tf in fa._ALL_TFS:
        assert live._calc.get_live_indicators(tf) == replay._calc.get_live_indicators(tf)
    # Publication occurs at arrival; a later tick publishes the recovered buckets.
    for actor in (live, replay):
        actor.on_trade_tick(tick(START + 922000))
    assert live._registry._store == replay._registry._store


@pytest.mark.parametrize('cls', [FootprintCalculator, fa.NativeFootprintCalculator])
def test_overflow_discards_oldest_and_warns_once(cls, footprint_logs):
    caplog = footprint_logs
    actor = Actor(cls)
    for i in range(50_000):
        actor.on_trade_tick(tick(END + 1 + i))
    with caplog.at_level(logging.WARNING):
        actor.on_trade_tick(tick(END + 50_001))
        actor.on_trade_tick(tick(END + 50_002))
    assert actor._calc._pending_count == 50_000
    assert actor._calc._pending_by_tf['5m'][0]['timestamp'] == END + 3
    assert [r.message for r in caplog.records if r.levelno == logging.ERROR] == [
        f'Trade ts {END + i} fuera del periodo activo [5m] ({START}-{END}) — descartado'
        for i in (1, 2)
    ]
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    assert actor._calc._check_counter == 2


@pytest.mark.parametrize('cls', [FootprintCalculator, fa.NativeFootprintCalculator])
def test_pending_equal_new_period_start_is_discarded(cls):
    actor = Actor(cls)
    actor.on_trade_tick(tick(START + 1))
    actor.on_bar(bar(END))
    actor.on_trade_tick(tick(START + 600001))
    actor.on_trade_tick(tick(START + 900000, 95200))
    actor.on_bar(bar(START + 900000))
    assert actor._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == 0


@pytest.mark.parametrize('cls', [FootprintCalculator, fa.NativeFootprintCalculator])
@pytest.mark.parametrize('trade', [
    {'timestamp': END + 1, 'price': 95000, 'quantity': 1},
    {'timestamp': str(END + 1), 'price': '95000', 'quantity': '1'},
])
def test_pending_normalizes_inputs(cls, trade):
    actor = Actor(cls)
    actor._calc.add_trade(trade)
    actor.on_bar(bar(END))
    assert actor._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == 1


@pytest.mark.parametrize('cls', [FootprintCalculator, fa.NativeFootprintCalculator])
@pytest.mark.parametrize('same_timestamp', [False, True])
def test_overflow_evicts_global_arrival_group(cls, same_timestamp):
    actor = Actor(cls)
    for e in (END, END + 300000):
        actor.on_bar(bar(e))
    e = START + 900000
    actor.on_trade_tick(tick(e + 2))
    actor.on_trade_tick(tick(e + (2 if same_timestamp else 1)))
    for i in range(24998):
        actor.on_trade_tick(tick(e + (2 if same_timestamp else 3 + i)))
    actor.on_trade_tick(tick(e + 25100))
    for tf in ('5m', '15m'):
        q = actor._calc._pending_by_tf[tf]
        assert len(q) == 25000
        assert q[0]['timestamp'] == e + (2 if same_timestamp else 1)
        assert q[0]['_sequence'] == 2
