"""Bounded stock-bus synthetic live assembly parity, not a trading-node test."""
import pytest
from nautilus_trader.model.data import Bar, BarType, TradeTick
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.identifiers import TraderId
from results.rust_engine.offline_live_bus_parity import run_probe, synthetic_ticks, offline_fence
from results.rust_engine.registry_write_observer import _encode


@pytest.mark.parametrize('endpoint', ['ExecEngine.execute', 'RiskEngine.execute'])
def test_stock_bus_denies_order_endpoints(endpoint):
    from results.rust_engine.offline_live_bus_parity import register_order_guards, OfflineOrderDenied
    bus = MessageBus(trader_id=TraderId('OFFLINE-001'), clock=TestClock())
    register_order_guards(bus)
    with pytest.raises(OfflineOrderDenied, match='offline'):
        bus.send(endpoint, object())


def test_fence_denies_factories_and_restores(monkeypatch):
    import socket
    import nautilus_trader.adapters.binance.factories as factories
    import backend_nautilus.live.sandbox_factory as sandbox
    original = factories.BinanceLiveDataClientFactory
    with offline_fence(monkeypatch):
        for target in (factories.BinanceLiveDataClientFactory,
                       factories.BinanceLiveExecClientFactory,
                       sandbox.SandboxLiveExecClientFactory, socket.socket):
            with pytest.raises(AssertionError, match='offline'):
                target()
    assert factories.BinanceLiveDataClientFactory is original


def test_rejects_bad_time_tapes(monkeypatch, tmp_path):
    tape = synthetic_ticks()
    with pytest.raises(ValueError, match='timestamp'):
        run_probe(tape[::-1], monkeypatch, tmp_path)
    t = tape[0]
    bad = TradeTick(t.instrument_id, t.price, t.size, t.aggressor_side, t.trade_id, t.ts_event, t.ts_init + 1)
    with pytest.raises(ValueError, match='timestamp'):
        run_probe((bad,), monkeypatch, tmp_path)


def test_live_bus_trade_parity(monkeypatch, tmp_path):
    result = run_probe(synthetic_ticks(), monkeypatch, tmp_path)
    assert result['off']['writes'] == result['on']['writes']
    assert result['off']['writes'] > 0
    assert result['off']['digest'] == result['on']['digest']
    assert result['off']['tick_writes'] > 0
    assert result['off']['tick_writes'] == result['on']['tick_writes']
    assert result['off']['checkpoints'] == result['on']['checkpoints']
    assert len(set(result['off']['checkpoints'])) > 1
    assert result['off']['delta'] == result['on']['delta']
    assert result['off']['delta'][0] == _encode(0.5).hex()
    assert result['on']['hosts'] == 27


@pytest.mark.parametrize('init_offset', [0, -1])
def test_mixed_ingress_observes_each_bar_and_trade(monkeypatch, tmp_path, init_offset):
    ticks = synthetic_ticks()
    bar_type = BarType.from_str('BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL')
    close_ns = ticks[0].ts_event + 300_000_000_000
    bar = Bar(bar_type, Price.from_str('68000'), Price.from_str('68030'),
              Price.from_str('68000'), Price.from_str('68030'), Quantity.from_str('2'),
              close_ns, close_ns + init_offset)
    original_times = (bar.ts_event, bar.ts_init)
    later = tuple(TradeTick(t.instrument_id, t.price, t.size, t.aggressor_side,
                            t.trade_id, close_ns + (i + 1) * 1_000_000_000,
                            close_ns + (i + 1) * 1_000_000_000)
                  for i, t in enumerate(ticks[4:]))
    result = run_probe((*ticks[:4], bar, *later), monkeypatch, tmp_path, mixed=True)
    assert (bar.ts_event, bar.ts_init) == original_times
    off, on = result['off'], result['on']
    assert off['checkpoints'] == on['checkpoints']
    assert off['writes'] == on['writes']
    assert off['digest'] == on['digest']
    assert off['event_writes'] == on['event_writes']
    assert len(off['event_writes']) == 9
    assert off['event_writes'][4] > 0
    assert sum(off['event_writes'][:4] + off['event_writes'][5:]) > 0
    assert off['topics'] == on['topics']
    assert off['topics'][str(bar_type)] == f'data.bars.{bar_type}'
    assert off['topics']['trades'] == 'data.trades.BINANCE.BTCUSDT-PERP'
    assert len(off['subscriber_counts']) == len(on['subscriber_counts']) == 9
    assert all(count > 0 for count in off['subscriber_counts'] + on['subscriber_counts'])


@pytest.mark.parametrize('init_offset', [-2, 1])
def test_mixed_rejects_other_bar_clock_offsets(monkeypatch, tmp_path, init_offset):
    tick = synthetic_ticks()[0]
    bar_type = BarType.from_str('BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL')
    bar = Bar(bar_type, tick.price, tick.price, tick.price, tick.price, tick.size,
              tick.ts_event + 1_000_000_000, tick.ts_event + 1_000_000_000 + init_offset)
    with pytest.raises(ValueError, match='timestamp'):
        run_probe((tick, bar), monkeypatch, tmp_path, mixed=True)
    assert list(tmp_path.iterdir()) == []


def test_mixed_rejects_decreasing_init_at_equal_event(monkeypatch, tmp_path):
    tick = synthetic_ticks()[0]
    bar_type = BarType.from_str('BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL')
    bar = Bar(bar_type, tick.price, tick.price, tick.price, tick.price, tick.size,
              tick.ts_event, tick.ts_event - 1)
    with pytest.raises(ValueError, match='timestamp'):
        run_probe((tick, bar), monkeypatch, tmp_path, mixed=True)
    assert list(tmp_path.iterdir()) == []


def test_mixed_rejects_decreasing_event_time(monkeypatch, tmp_path):
    ticks = synthetic_ticks()
    bar_type = BarType.from_str('BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL')
    bar = Bar(bar_type, ticks[0].price, ticks[0].price, ticks[0].price,
              ticks[0].price, ticks[0].size, ticks[0].ts_event, ticks[0].ts_init)
    with pytest.raises(ValueError, match='timestamp'):
        run_probe((ticks[1], bar), monkeypatch, tmp_path, mixed=True)
    assert list(tmp_path.iterdir()) == []


def test_mixed_rejects_unequal_trade_clocks(monkeypatch, tmp_path):
    tick = synthetic_ticks()[0]
    bad = TradeTick(tick.instrument_id, tick.price, tick.size, tick.aggressor_side,
                    tick.trade_id, tick.ts_event, tick.ts_event - 1)
    with pytest.raises(ValueError, match='timestamp'):
        run_probe((bad,), monkeypatch, tmp_path, mixed=True)
    assert list(tmp_path.iterdir()) == []


def test_mixed_rejects_unsubscribed_bar(monkeypatch, tmp_path):
    tick = synthetic_ticks()[0]
    bar_type = BarType.from_str('BTCUSDT-PERP.BINANCE-1-MINUTE-LAST-EXTERNAL')
    bar = Bar(bar_type, tick.price, tick.price, tick.price, tick.price, tick.size,
              tick.ts_event, tick.ts_init)
    with pytest.raises(ValueError, match='no live actor subscription'):
        run_probe((tick, bar), monkeypatch, tmp_path, mixed=True)


def test_dropped_trade_changes_trace(monkeypatch, tmp_path):
    full = tmp_path / 'full'
    dropped = tmp_path / 'dropped'
    full.mkdir()
    dropped.mkdir()
    tape = synthetic_ticks()
    a = run_probe(tape, monkeypatch, full)
    b = run_probe(tape[:-1], monkeypatch, dropped)
    for lane in ('off', 'on'):
        assert a[lane]['tick_writes'] > b[lane]['tick_writes'] > 0
        assert a[lane]['digest'] != b[lane]['digest']
