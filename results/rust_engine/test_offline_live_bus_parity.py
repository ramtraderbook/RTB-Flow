"""Bounded stock-bus synthetic live assembly parity, not a trading-node test."""
import pytest
from nautilus_trader.model.data import TradeTick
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
