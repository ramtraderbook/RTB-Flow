import sys
from types import SimpleNamespace

import pytest
from nautilus_trader.live import node
from backend_nautilus.live import execution_gate
from backend_nautilus.signals import strategy_loader
from scripts import run_live_nautilus as runner


@pytest.mark.parametrize('lane', ['--testnet-exec', '--real'])
def test_exec_client_loads_traded_instrument(monkeypatch, lane):
    monkeypatch.setattr(sys, 'argv', ['runner', '--strategy', 'fixture', lane, '--session-id', 'fixture', '--confirm-mainnet', 'fixture'])
    monkeypatch.setattr(runner, '_load_dotenv', lambda *_: None)
    monkeypatch.setattr(runner, '_find_strategy_file', lambda *_: 'fixture.yaml')
    monkeypatch.setattr(strategy_loader, 'load_loaded_strategy', lambda *_: SimpleNamespace(sha256='fixture', strategies=[]))
    for name in ('_reject_replay_only_depth_live', '_check_live_feed_coverage', '_check_latency_receipt', '_check_robustness_receipt', '_precheck_market_data_or_exit'):
        monkeypatch.setattr(runner, name, lambda *a, **k: None)
    monkeypatch.setattr(runner, '_read_crash_recovery_state', lambda *a: {'capital': 200})
    monkeypatch.setattr(runner, '_layering_actor_needed', lambda *a, **k: False)
    monkeypatch.setattr(runner, '_build_actors_and_strategy', lambda **kw: ([], SimpleNamespace()))
    monkeypatch.setattr(execution_gate, 'assert_mainnet_safe', lambda *a: None)
    monkeypatch.setattr(execution_gate, 'check_mainnet_confirm_token', lambda *a: True)
    for key in ('BINANCE_API_KEY', 'BINANCE_API_SECRET', 'BINANCE_FUTURES_TESTNET_API_KEY', 'BINANCE_FUTURES_TESTNET_API_SECRET'):
        monkeypatch.setenv(key, key)
    class Captured(Exception):
        pass
    captured = []
    def capture(config):
        captured.append(config)
        raise Captured
    monkeypatch.setattr(node, 'TradingNode', capture)
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 1
    assert len(captured) == 1
    assert captured[0].exec_clients['BINANCE'].instrument_provider.load_ids == frozenset({'BTCUSDT-PERP.BINANCE'})
