"""Out-of-domain OI inputs are rejected before touching the shared engine."""

import pytest

from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal


class ReentrantEvent(dict):
    def __init__(self, engine, **values):
        super().__init__(values)
        self.engine = engine

    def get(self, *args):
        self.engine.key_table()
        return super().get(*args)


@pytest.mark.parametrize('slot', ['funding', 'net_positions'])
def test_cached_value_finalizer_can_reenter_on_recompute(slot):
    engine = IndicatorEngine()
    observed = []
    class Probe:
        def __del__(self):
            try:
                engine.key_table()
                observed.append('ok')
            except Exception as exc:
                observed.append(type(exc).__name__)
    if slot == 'funding':
        event = {'funding_rate': 0.001, 'next_funding_time': 28800000, 'timestamp': 1800000}
        engine.funding_seed([event])
        engine.funding_state()['funding_history'][0]['extra'] = Probe()
        engine.funding_seed([event])
    else:
        event = {'timestamp': 1800000, 'longAccount': 0.5, 'shortAccount': 0.5, 'longShortRatio': 1.0}
        engine.net_positions_on_data(event)
        engine.net_positions_state()['net_divergence']['extra'] = Probe()
        engine.net_positions_on_data(event)
    assert observed == ['ok']


def test_funding_seed_rejects_reentrant_dict_before_mutation(tmp_path):
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='funding')
    event = ReentrantEvent(host._engine, funding_rate=0.001, next_funding_time=28800000, timestamp=1800000)
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host.seed_mark_events([event])
    assert host._engine.__getstate__() == before


def test_bar_stats_lookup_can_reenter_shared_engine(tmp_path):
    from types import SimpleNamespace
    from nautilus_trader.model.enums import AggressorSide
    from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor

    left, right = RecordingRegistry(), RecordingRegistry()
    reference = BarStatsActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='bar_stats')
    def lookup(ms):
        host._engine.key_table()
        return 100.0 + ms / 300_000
    reference._oi_lookup.get = lambda ms: 100.0 + ms / 300_000
    host._oi_lookup.get = lookup
    for ms in (300_000, 600_000):
        tick = SimpleNamespace(ts_event=ms * 1_000_000, price=100.0, size=1.0,
                               aggressor_side=AggressorSide.BUYER)
        reference.on_trade_tick(tick)
        host.on_trade_tick(tick)
    assert_writes_equal(right.events, left.events)


def test_price_levels_calendar_and_seed_can_reenter(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from nautilus_trader.model.enums import AggressorSide
    from backend_nautilus.indicators.general import price_levels
    from backend_nautilus.indicators import native_engine_actor
    from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsActor

    stamp = 1_785_542_400_000
    rows = [{'timestamp': stamp - 86_400_000, 'high': 110.0, 'low': 90.0}]
    left, right = RecordingRegistry(), RecordingRegistry()
    reference = PriceLevelsActor(left, data_dir=tmp_path, replay_start_ms=stamp)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='price_levels', replay_start_ms=stamp)
    original_calendar = price_levels._current_period_start
    original_seed = price_levels.PriceLevelTracker.seed_from_daily_klines
    def calendar(*args):
        host._engine.key_table()
        return original_calendar(*args)
    def seed(tracker, klines):
        host._engine.key_table()
        return original_seed(tracker, klines)
    monkeypatch.setattr(price_levels, '_current_period_start', calendar)
    monkeypatch.setattr(price_levels.PriceLevelTracker, 'seed_from_daily_klines', seed)
    monkeypatch.setattr(native_engine_actor, 'aggregate_klines_1d', lambda *args, **kwargs: rows)
    reference._calc.seed_from_daily_klines(rows)
    host._seed_from_klines()
    for ms in (stamp, stamp + 86_400_000):
        tick = SimpleNamespace(ts_event=ms * 1_000_000, price=100.0, size=1.0,
                               aggressor_side=AggressorSide.BUYER)
        reference.on_trade_tick(tick)
        host.on_trade_tick(tick)
    assert_writes_equal(right.events, left.events)


def test_aggressive_warning_handler_can_reenter(tmp_path):
    import logging
    from types import SimpleNamespace
    from nautilus_trader.model.enums import AggressorSide
    from backend_nautilus.indicators.orderflow.aggressive import logger
    from backend_nautilus.indicators.orderflow.aggressive_actor import AggressiveOrderTrackerActor

    left, right = RecordingRegistry(), RecordingRegistry()
    reference = AggressiveOrderTrackerActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='aggressive')
    records = []
    class Handler(logging.Handler):
        def emit(self, record):
            host._engine.key_table()
            records.append((record.levelno, record.getMessage()))
    handler = Handler()
    old_level, old_disabled, old_global = logger.level, logger.disabled, logging.root.manager.disable
    logger.setLevel(logging.WARNING)
    logger.disabled = False
    logging.disable(logging.NOTSET)
    logger.addHandler(handler)
    try:
        tick = SimpleNamespace(ts_event=1_785_542_400_000_000_000, price=100.0, size=0.01,
                               aggressor_side=AggressorSide.BUYER)
        for actor in (reference, host):
            for _ in range(120_000):
                actor.on_trade_tick(tick)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.disabled = old_disabled
        logging.disable(old_global)
    assert len(records) == 2 and records[0] == records[1]
    assert_writes_equal(right.events, left.events)


def test_volume_profile_age_avoids_python_parser_under_borrow(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from nautilus_trader.model.enums import AggressorSide
    from backend_nautilus.indicators.general import volume_profile as vp

    stamp = 1_785_715_200_000
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='volume_profile')
    oracle = vp.VolumeProfileCalculator()
    oracle._naked.add(90000.0, '1D', '2026-07-01T00:00:00Z', 1.0)
    from backend_nautilus.indicators.native_engine_actor import _volume_profile_seed_trade_state
    _volume_profile_seed_trade_state(host._engine, oracle)
    tick = SimpleNamespace(ts_event=stamp * 1_000_000, price=100000.0, size=1.0,
                           aggressor_side=AggressorSide.BUYER)
    oracle.update_trade({'timestamp': stamp, 'price': tick.price, 'quantity': tick.size,
                         'is_buyer_maker': False})
    expected = list(oracle.get_indicators().items())
    def parser(value):
        host._engine.key_table()
        return vp.datetime.fromisoformat(value.replace('Z', '+00:00'))
    monkeypatch.setattr(vp, '_parse_date_formed', parser)
    host.on_trade_tick(tick)
    assert_writes_equal(host._registry.events, expected)


def test_volume_profile_seed_rejects_date_subclass_before_engine_change(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend_nautilus.indicators import native_engine_actor
    from backend_nautilus.indicators.general.volume_profile import VolumeProfileCalculator

    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='volume_profile', replay_start_ms=1)
    calls = []
    class Date(str):
        def replace(self, *args):
            calls.append('replace')
            host._engine.key_table()
            return super().replace(*args)
    calc = VolumeProfileCalculator()
    naked = {'4h': [], 'daily': [{'price': 90.0, 'timeframe': '1D',
                                  'date_formed': Date('2026-07-01'), 'volume': 1.0}],
             'weekly': [], 'monthly': []}
    calc._naked = SimpleNamespace(get_all_by_category=lambda: naked)
    reference = SimpleNamespace(_seed=lambda: None, _calc=calc, _bars_1h=[], _bars_1d=[],
                                _hour_bar=None, _day_bar=None, _refreshed_day_ms=0)
    monkeypatch.setattr(native_engine_actor, 'VolumeProfileActor', lambda *args, **kwargs: reference)
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host._seed()
    assert calls == []
    assert host._engine.__getstate__() == before


def test_footprint_seed_attribute_access_does_not_borrow_engine(tmp_path, monkeypatch):
    from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor
    from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path,
                             slot='footprint', replay_start_ms=300000)
    calls = []
    class InstrumentedCalculator(FootprintCalculator):
        def __getattribute__(self, name):
            if name == '_active':
                host._engine.key_table()
                calls.append(name)
            return super().__getattribute__(name)
    def install(actor):
        actor._calc.__class__ = InstrumentedCalculator
    monkeypatch.setattr(FootprintActor, '_seed_live_bars', install)
    host._seed_footprint()
    assert calls == ['_active']


def test_vwap_exception_constructor_can_reenter_engine(monkeypatch):
    from backend_nautilus.indicators import errors
    engine = IndicatorEngine()
    original = errors.MissingSimTimeError
    class ReentrantError(original):
        def __init__(self, *args):
            engine.key_table()
            super().__init__(*args)
    monkeypatch.setattr(errors, 'MissingSimTimeError', ReentrantError)
    with pytest.raises(ReentrantError, match='MultiPeriodVWAPCalculator.update_with_trade'):
        engine.vwap_multiperiod_on_trade(0, 100.0, 1.0)


def test_volume_profile_seed_calculator_access_can_reenter(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend_nautilus.indicators import native_engine_actor
    from backend_nautilus.indicators.general.volume_profile import VolumeProfileCalculator
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='volume_profile', replay_start_ms=1)
    calc = VolumeProfileCalculator()
    original = calc._trade_calcs['4h']
    calls = []
    class Instrumented:
        @property
        def _profile(self):
            host._engine.key_table()
            calls.append('profile')
            return original._profile
    calc._trade_calcs['4h'] = Instrumented()
    ref = SimpleNamespace(_seed=lambda: None, _calc=calc, _bars_1h=[], _bars_1d=[],
                          _hour_bar=None, _day_bar=None, _refreshed_day_ms=0)
    monkeypatch.setattr(native_engine_actor, 'VolumeProfileActor', lambda *args, **kwargs: ref)
    host._seed()
    assert calls == ['profile']


def test_volume_profile_exception_constructor_can_reenter_engine(monkeypatch):
    from backend_nautilus.indicators import errors
    from backend_nautilus.indicators.general.volume_profile import VolumeProfileCalculator
    engine = IndicatorEngine()
    calc = VolumeProfileCalculator()
    calc._naked.add(90000.0, '1D', '2026-07-01T00:00:00Z', 1.0)
    from backend_nautilus.indicators.native_engine_actor import _volume_profile_seed_trade_state
    _volume_profile_seed_trade_state(engine, calc)
    original = errors.MissingSimTimeError
    class ReentrantError(original):
        def __init__(self, *args):
            engine.key_table()
            super().__init__(*args)
    monkeypatch.setattr(errors, 'MissingSimTimeError', ReentrantError)
    with pytest.raises(ReentrantError, match='VolumeProfileCalculator._calc_age_days'):
        engine.volume_profile_on_trade(0, 100000.0, 1.0, False)


def test_vwap_seed_rejects_hook_rows_before_mutation(tmp_path, monkeypatch):
    from backend_nautilus.indicators import native_engine_actor
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path,
                             slot='vwap_multiperiod', replay_start_ms=300000)
    calls = []
    class Row(dict):
        def __getitem__(self, key):
            calls.append(key)
            return super().__getitem__(key)
    row = Row(timestamp=0, high=110.0, low=90.0, close=100.0, volume=1.0)
    monkeypatch.setattr(native_engine_actor, 'aggregate_klines_1h', lambda *args: [row])
    monkeypatch.setattr(native_engine_actor, 'aggregate_klines_1d', lambda *args: [])
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host._seed()
    assert calls == []
    assert host._engine.__getstate__() == before
    assert host._registry.events == []


def test_checkpoint_rejects_pickle_reducers_without_executing_them(capsys):
    import pickle
    class Payload:
        def __reduce__(self):
            return (print, ('checkpoint reducer executed',))
    engine = IndicatorEngine()
    before = engine.__getstate__()
    payload = pickle.dumps(Payload())
    with pytest.raises(ValueError):
        engine.__setstate__(payload)
    assert capsys.readouterr().out == ''
    assert engine.__getstate__() == before


def test_checkpoint_encode_does_not_hold_engine_borrow():
    engine = IndicatorEngine()
    calls = []
    class Reducible:
        def __reduce__(self):
            engine.key_table()
            calls.append('reentered')
            return (float, (1.0,))
    engine.flow_ema_on_data('5m', {'delta_5m': Reducible()}, 0, 0)
    engine.__getstate__()
    assert calls == ['reentered']


def test_imbalance_seed_rejects_reentrant_rows_before_mutation(tmp_path):
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='imbalance')
    calls = []
    class Row(dict):
        def __getitem__(self, key):
            calls.append(key)
            return super().__getitem__(key)
    row = Row(timestamp=0, price=100.0, quantity=1.0, is_buyer_maker=False)
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host.seed_from_aggtrades([row], replay_start_ms=300000)
    assert calls == []
    assert host._engine.__getstate__() == before
    assert host._registry.events == []
    host.seed_from_aggtrades([dict(row)], replay_start_ms=300000, timeframes=('5m',))
    assert host._imbalance_warmup_result.processed_trades == 1


def test_cvd_seed_rejects_reentrant_rows_before_mutation(tmp_path, monkeypatch):
    from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='cvd')
    calls = []
    class Row(dict):
        def get(self, *args):
            calls.append('get')
            return super().get(*args)
    row = Row(volume=2.0, taker_buy_base_vol=1.0, timestamp=0, close=100.0)
    monkeypatch.setattr(CVDActor, '_seed_all_from_parquet',
                        lambda actor, now: actor._cvd_calc.seed_from_klines('5m', [row]))
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host._seed_all_from_parquet(300000)
    assert calls == []
    assert host._engine.__getstate__() == before
    assert host._registry.events == []


def test_net_positions_rejects_reentrant_live_event_before_mutation(tmp_path):
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='net_positions')
    calls = []
    class Number(float):
        def __float__(self):
            calls.append('float')
            return super().__float__()
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host.inject_net_live(dict(timestamp=0, longAccount=Number(0.5)))
    assert calls == []
    assert host._engine.__getstate__() == before
    assert host._registry.events == []


def test_net_positions_rejects_recorded_hook_before_seed(tmp_path, monkeypatch):
    from backend_nautilus.indicators.general.net_positions_actor import NetPositionsActor
    calls = []
    class Row(dict):
        def __getitem__(self, key):
            calls.append(key)
            return super().__getitem__(key)
    row = Row(timestamp=0, longAccount=0.5)
    monkeypatch.setattr(NetPositionsActor, '_load_recorded_events',
                        lambda actor: setattr(actor, '_events', [row]))
    with pytest.raises(TypeError):
        NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='net_positions')
    assert calls == []


def test_absorption_seed_rejects_reentrant_rows_before_mutation(tmp_path):
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='absorption')
    calls = []
    class Row(dict):
        def get(self, *args):
            calls.append('get')
            return super().get(*args)
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host.seed_history('5m', [Row(open_time_ms=0, volume=2.0)], 300000)
    assert calls == []
    assert host._engine.__getstate__() == before
    assert host._registry.events == []
    host.seed_history('5m', [{'open_time_ms': 0, 'volume': 2.0}], 300000)
    assert host._engine.__getstate__() != before


def test_delta_seed_rejects_reentrant_rows_before_mutation(tmp_path, monkeypatch):
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='delta')
    calls = []
    class Row(dict):
        def get(self, *args):
            calls.append('get')
            host._engine.key_table()
            return super().get(*args)
    row = Row(volume=2.0, taker_buy_base_vol=1.0, timestamp=300000.0)
    monkeypatch.setattr(DeltaActor, '_seed_all', lambda actor, now: actor._delta_calc.seed_from_klines('5m', [row]))
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host._seed_all(300000)
    assert calls == []
    assert host._engine.__getstate__() == before
    assert host._registry.events == []


class RecordingRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.events = []

    def set(self, key, value):
        super().set(key, value)
        self.events.append((key, value))


def pair(tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    return (OITrackerActor(left, data_dir=tmp_path),
            NativeEngineActor(right, data_dir=tmp_path, slot='oi_tracker'), left, right)


@pytest.mark.parametrize('which,value', [('oi', 'hook'), ('ts', 'hook'), ('oi', 'int'), ('ts', 'int')])
def test_oi_rejects_hook_inputs_atomically(tmp_path, which, value):
    actor, host, left, right = pair(tmp_path)
    calls = []

    class Hook(float):
        def __int__(self):
            calls.append('int')
            host._engine.key_table()
            return super().__int__()

        def __float__(self):
            calls.append('float')
            host._engine.key_table()
            return super().__float__()

        def __round__(self, digits=None):
            calls.append('round')
            host._engine.key_table()
            return super().__round__(digits)

    before = host._engine.__getstate__()
    bad = Hook(1000.0) if value == 'hook' else 1000
    args = (bad, 300000.0) if which == 'oi' else (1000.0, bad)
    with pytest.raises(TypeError, match='^inject_oi_live: oi_value/ts_ms must be float$'):
        host.inject_oi_live(*args)
    assert calls == []
    assert host._engine.__getstate__() == before
    assert right.events == []
    actor.inject_oi_live(1000.0, 300000.0)
    host.inject_oi_live(1000.0, 300000.0)
    assert_writes_equal(right.events, left.events)


@pytest.mark.parametrize('oi,ts', [(1000.0, 300000.0),
    (float('nan'), 300000.0), (float('inf'), 300000.0), (-float('inf'), 300000.0),
    (-0.0, 300000.0), (1000.0, float(2**63)), (1000.0, float('nan')),
    (1000.0, float('inf')), (1e300, 300000.0), (1000.0, 1e30)])
def test_oi_builtin_edge_parity(tmp_path, oi, ts):
    actor, host, left, right = pair(tmp_path)
    def outcome(target):
        try:
            target.inject_oi_live(oi, ts)
            return None
        except Exception as exc:
            return type(exc), str(exc)
    assert outcome(host) == outcome(actor)
    assert_writes_equal(right.events, left.events)
    for (lk, lv), (rk, rv) in zip(left.events, right.events):
        assert lk == rk
        assert type(lv) is type(rv)
    actor.inject_oi_live(42.0, 600000.0)
    host.inject_oi_live(42.0, 600000.0)
    assert_writes_equal(right.events, left.events)


def test_oi_large_timestamp_periods_remain_ordered(tmp_path):
    actor, host, left, right = pair(tmp_path)
    for ts in (1e30, 2e30, 1e30):
        actor.inject_oi_live(1000.0, ts)
        host.inject_oi_live(1000.0, ts)
        assert_writes_equal(right.events, left.events)


def test_oi_timestamp_outside_i128_is_atomic(tmp_path):
    _, host, _, right = pair(tmp_path)
    before = host._engine.__getstate__()
    for ts in (1e300, -1e300):
        with pytest.raises(ValueError, match='timestamp outside i128 range'):
            host.inject_oi_live(1000.0, ts)
        assert host._engine.__getstate__() == before
        assert right.events == []
    host.inject_oi_live(1000.0, 300000.0)
    assert right.events


def test_oi_primitive_engine_matches_host(tmp_path):
    _, host, _, right = pair(tmp_path)
    engine = IndicatorEngine()
    host.inject_oi_live(1000.0, 300000.0)
    assert engine.oi_tracker_claim_period(300000)
    engine.oi_tracker_push_short(1000.0, 300000.0)
    engine.oi_tracker_push_price(300000.0)
    assert engine.oi_tracker_compute(1000.0, 300000.0) == right.events
