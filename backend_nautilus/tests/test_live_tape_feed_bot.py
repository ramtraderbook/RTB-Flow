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
        assert issubclass(factory, TapeClientFactory)
        if environment == BinanceEnvironment.TESTNET:
            assert on.binance_data_config is config and on.publish_instrument is True
        else:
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


def test_paper_warm_flag_is_accepted(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'example', '--tape-feed', '--warm-state-dir', 'state'])
    args = parse_args()
    assert args.warm_state_dir == 'state'
    assert args.tape_feed


def test_tape_status_includes_error():
    from scripts.run_live_nautilus import _bot_market_data
    from types import SimpleNamespace
    client = SimpleNamespace(state=lambda: {'error': 'bad feed', 'stale': True})
    assert _bot_market_data(client, None)['error'] == 'bad feed'


def test_warm_prepare_failure_exits_three(monkeypatch):
    from scripts.run_live_nautilus import _prepare_bot_warm
    from backend_nautilus.live import warm_startup
    import logging
    monkeypatch.setattr(warm_startup, 'prepare_warm_state', lambda *a, **k: (_ for _ in ()).throw(ValueError('bad checkpoint')))
    with pytest.raises(SystemExit) as exc:
        _prepare_bot_warm('state', 'data', logging.getLogger(__name__))
    assert exc.value.code == 3


def test_warm_restore_releases_only_after_restore(monkeypatch):
    from backend_nautilus.live import warm_startup
    from types import SimpleNamespace
    import threading
    calls = []
    monkeypatch.setattr(warm_startup, 'restore_warm_state', lambda *a, **kw: calls.append(('restore', kw)))
    client = SimpleNamespace(release=lambda: calls.append(('release', {})))
    prepared = SimpleNamespace(blob=b'state', context=object())
    actor = warm_startup.WarmRestoreActor([], object(), prepared, lambda: client, threading.Event(), lambda: calls.append(('stop', {})))
    actor.on_start()
    assert calls == [('restore', {'subset': True}), ('release', {})]


def test_warm_restore_failure_keeps_gate_closed(monkeypatch):
    from backend_nautilus.live import warm_startup
    from types import SimpleNamespace
    import threading
    calls = []
    monkeypatch.setattr(warm_startup, 'restore_warm_state', lambda *a, **kw: (_ for _ in ()).throw(ValueError('bad state')))
    client = SimpleNamespace(release=lambda: calls.append('release'))
    failure = threading.Event()
    actor = warm_startup.WarmRestoreActor([], object(), SimpleNamespace(blob=b'', context=object()), lambda: client, failure, lambda: calls.append('stop'))
    actor.on_start()
    assert failure.is_set()
    assert calls == ['stop']


def test_warm_tape_selection():
    from types import SimpleNamespace
    from scripts.run_live_nautilus import _tape_data_selection
    from nautilus_trader.adapters.binance.config import BinanceDataClientConfig
    from nautilus_trader.adapters.binance.common.enums import BinanceAccountType
    prepared = SimpleNamespace(context=SimpleNamespace(last_trade_id=42), carry={'last': {}, 'pending': {}})
    config, _ = _tape_data_selection(True, BinanceDataClientConfig(account_type=BinanceAccountType.USDT_FUTURES), prepared)
    assert config.gate and config.last_replayed_id == 42 and config.carry == prepared.carry
    assert not config.cold_start


def test_tape_feed_is_opt_in(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'example'])
    assert parse_args().tape_feed is False
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'example', '--tape-feed'])
    assert parse_args().tape_feed is True
