"""Offline CLI guards for the opt-in tape market-data feed."""
import sys

import pytest

from scripts.run_live_nautilus import parse_args


def test_data_client_selection_and_provider_config():
    from scripts.run_live_nautilus import _tape_data_selection
    from nautilus_trader.adapters.binance.config import BinanceDataClientConfig
    from nautilus_trader.adapters.binance.common.enums import BinanceAccountType, BinanceEnvironment
    from nautilus_trader.adapters.binance.factories import BinanceLiveDataClientFactory, get_ws_base_url, get_http_base_url
    from backend_nautilus.live.tape_client import TapeClientConfig
    for environment in (BinanceEnvironment.LIVE, BinanceEnvironment.TESTNET):
        config = BinanceDataClientConfig(account_type=BinanceAccountType.USDT_FUTURES, environment=environment)
        off, factory = _tape_data_selection(False, config)
        assert off is config and factory is BinanceLiveDataClientFactory
        from nautilus_trader.config import TradingNodeConfig
        from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
        execution = SandboxExecutionClientConfig(venue='BINANCE', starting_balances=['500 USDT'])
        before = TradingNodeConfig(data_clients={'BINANCE': config}, exec_clients={'BINANCE': execution})
        after = TradingNodeConfig(data_clients={'BINANCE': off}, exec_clients={'BINANCE': execution})
        assert before.json() == after.json()
        on, factory = _tape_data_selection(True, config)
        assert isinstance(on, TapeClientConfig)
        assert on.ws_base == get_ws_base_url(config.account_type, environment, False)
        assert on.rest_base == get_http_base_url(config.account_type, environment, False)
        from backend_nautilus.live.tape_client import TapeClientFactory
        assert factory is TapeClientFactory
        assert on.instrument_provider is None and on.publish_instrument is False
        assert on.cold_start is True
        selected = TradingNodeConfig(data_clients={'BINANCE': on}, exec_clients={'BINANCE': execution})
        assert selected.exec_clients['BINANCE'] is execution



@pytest.mark.parametrize('mainnet_flag', ['--real', '--mainnet-exec'])
def test_tape_feed_rejects_mainnet(monkeypatch, capsys, mainnet_flag):
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'example', '--tape-feed', mainnet_flag])
    with pytest.raises(SystemExit) as exc:
        parse_args()
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert '--tape-feed' in error
    assert 'paper/testnet' in error


@pytest.mark.parametrize('flags, message', [
    (['--warm-state-dir', 'state'], '--warm-state-dir requires --tape-feed'),
    (['--tape-feed', '--warm-state-dir', 'state', '--testnet'], 'warm state is unavailable for testnet'),
    (['--tape-feed', '--warm-state-dir', 'state', '--testnet-exec'], 'warm state is unavailable for testnet'),
])
def test_warm_state_invalid_combinations(monkeypatch, capsys, flags, message):
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'example', *flags])
    with pytest.raises(SystemExit) as exc:
        parse_args()
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_tape_feed_is_opt_in(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'example'])
    assert parse_args().tape_feed is False
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'example', '--tape-feed'])
    assert parse_args().tape_feed is True
