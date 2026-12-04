"""Live OI injection must not interrupt a borrowed shared indicator engine."""
import copy
import sys
import threading
from types import SimpleNamespace

import pytest
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest import engine_runner
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal
from backend_nautilus.tests.test_footprint_live_boundary import START, bar

SLOTS = ('ohlcv,price_levels,aggressive,vwap_multiperiod,volume_profile,bar_stats,'
         'footprint,sweep,cvd,delta,changepoint,oi_signals,imbalance,extras,velocity,flow_ema,absorption,'
         'level_rejection,trapped,flow_confluence,vwap,general_accumulators,'
         'oi_tracker,funding,net_positions,liquidation,technical')


def build(monkeypatch, tmp_path):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', SLOTS)
    bus = []
    original = engine_runner._make_flow_ema_actor
    def capture(*args, **kwargs):
        actor = original(*args, **kwargs)
        bus.append(actor)
        return actor
    # Restore the factory after each build, so repeated builds do not wrap it.
    with monkeypatch.context() as patch:
        patch.setattr(engine_runner, '_make_flow_ema_actor', capture)
        registry, bars, ticks = engine_runner.build_registry_and_actors(
            tmp_path, START, InstrumentId.from_str('BTCUSDT-PERP.BINANCE'))
    native = [a for a in bars + ticks + bus if isinstance(a, NativeEngineActor)]
    assert {a._native_slot for a in native} == set(SLOTS.split(','))
    engine = native[0]._engine
    assert all(a._engine is engine for a in native)
    return registry, bars, ticks, next(a for a in native if a._native_slot == 'oi_tracker')


def tape():
    for i in range(2400):
        ms = START + i * 4000
        tick = SimpleNamespace(trade_id=str(i), ts_event=ms * 1_000_000,
                               ts_init=ms * 1_000_000, price=95000.0 + i % 31,
                               size=0.01 + (i % 3) * 0.01,
                               aggressor_side=AggressorSide.SELLER if i % 2 else AggressorSide.BUYER)
        yield 'trade', tick
        if (i + 1) % 75 == 0:
            end = START + (i + 1) * 4000
            for tf, period in (('5m', 300000), ('15m', 900000), ('1h', 3600000)):
                if (end - START) % period == 0:
                    item = bar(end, tf)
                    item.open = item.high = item.low = item.close
                    item.volume = 10.0
                    yield 'bar', item


def run_tape(registry, bars, ticks, oi, oi_lock=None, oi_order=None):
    local = threading.local()
    writes = []
    original = registry.set
    def record(key, value):
        original(key, value)
        if getattr(local, 'slot', None) != 'oi_tracker' and not key.startswith('oi_'):
            writes.append((key, copy.deepcopy(value)))
    registry.set = record
    for kind, item in tape():
        for actor in (ticks if kind == 'trade' else bars):
            if not isinstance(actor, NativeEngineActor):
                continue
            local.slot = actor._native_slot
            if kind == 'trade' and actor is oi and oi_lock is not None:
                with oi_lock:
                    oi.on_trade_tick(item)
                    oi_order.append(('trade', item))
            else:
                (actor.on_trade_tick if kind == 'trade' else actor.on_bar)(item)
    return writes


@pytest.mark.parametrize('repetition', range(3))
def test_live_oi_concurrent_with_full_tape(monkeypatch, tmp_path, repetition):
    baseline = build(monkeypatch, tmp_path)
    expected = run_tape(*baseline)
    assert expected
    registry, bars, ticks, oi = build(monkeypatch, tmp_path)
    lock = threading.Lock()
    order = []
    barrier = threading.Barrier(2)
    errors = []
    actual = []

    def trades():
        try:
            barrier.wait()
            actual.extend(run_tape(registry, bars, ticks, oi, lock, order))
        except BaseException as exc:
            errors.append(exc)

    def inject():
        try:
            barrier.wait()
            for i in range(500):
                args = (1000.0 + i, float(START + i * 300000))
                with lock:
                    oi.inject_oi_live(*args)
                    order.append(('inject', args))
        except BaseException as exc:
            errors.append(exc)

    previous = sys.getswitchinterval()
    try:
        sys.setswitchinterval(1e-6)
        threads = [threading.Thread(target=trades), threading.Thread(target=inject)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(previous)
    if errors:
        raise errors[0]
    assert len([event for event, _ in order if event == 'inject']) == 500
    assert_writes_equal(actual, expected)
    reference = build(monkeypatch, tmp_path)[3]
    for kind, value in order:
        if kind == 'trade':
            reference.on_trade_tick(value)
        else:
            reference.inject_oi_live(*value)
    assert_writes_equal([('state', oi._engine.oi_tracker_state())],
                        [('state', reference._engine.oi_tracker_state())])
