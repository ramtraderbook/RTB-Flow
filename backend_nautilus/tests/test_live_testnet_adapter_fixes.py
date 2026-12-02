import asyncio
import json
import logging
from types import SimpleNamespace

import pytest


def _symbol(symbol, status):
    return dict(symbol=symbol, pair=symbol, contractType='PERPETUAL', deliveryDate=0,
                onboardDate=0, status=status, maintMarginPercent='0', requiredMarginPercent='0',
                baseAsset='BTC', quoteAsset='USDT', marginAsset='USDT', pricePrecision=2,
                quantityPrecision=3, baseAssetPrecision=8, quotePrecision=8,
                underlyingType='COIN', underlyingSubType=[], triggerProtect='0',
                liquidationFee='0', marketTakeBound='0', filters=[], orderTypes=[], timeInForce=[])


@pytest.mark.parametrize('btc_status,other_status,ok', [
    ('TRADING', 'TRADING_HALT', True), ('TRADING_HALT', 'TRADING', False),
    ('CLOSE', 'TRADING', False),
])
def test_exchange_info_status(btc_status, other_status, ok, monkeypatch):
    import msgspec
    from nautilus_trader.adapters.binance.futures.http.market import BinanceFuturesExchangeInfoHttp
    from nautilus_trader.adapters.binance.futures.schemas.market import BinanceFuturesExchangeInfo
    from scripts import run_live_nautilus as live
    live._install_exchange_info_status_shim()
    endpoint = object.__new__(BinanceFuturesExchangeInfoHttp)
    endpoint._get_resp_decoder = msgspec.json.Decoder(BinanceFuturesExchangeInfo)
    payload = dict(timezone='UTC', serverTime=0, rateLimits=[], exchangeFilters=[],
                   symbols=[_symbol('BTCUSDT', btc_status), _symbol('OTHERUSDT', other_status)])
    async def method(*args):
        return json.dumps(payload).encode()
    endpoint._method = method
    if ok:
        result = asyncio.run(endpoint.get())
        assert result.symbols[0].symbol == 'BTCUSDT'
        assert str(result.symbols[0].status).endswith('TRADING')
    else:
        with pytest.raises(ValueError, match='BTCUSDT'):
            asyncio.run(endpoint.get())


@pytest.mark.parametrize('status', ['TRADING_HALT', 'CLOSE'])
def test_runner_precheck_exits_before_node_for_bad_btc_status(status, capsys):
    import inspect
    import msgspec
    from nautilus_trader.adapters.binance.futures.http.market import BinanceFuturesExchangeInfoHttp
    from nautilus_trader.adapters.binance.futures.schemas.market import BinanceFuturesExchangeInfo
    from scripts import run_live_nautilus as live
    live._install_exchange_info_status_shim()
    endpoint = object.__new__(BinanceFuturesExchangeInfoHttp)
    endpoint._get_resp_decoder = msgspec.json.Decoder(BinanceFuturesExchangeInfo)
    async def method(*args):
        return json.dumps(dict(timezone='UTC', serverTime=0, rateLimits=[], exchangeFilters=[],
                               symbols=[_symbol('BTCUSDT', status)])).encode()
    endpoint._method = method
    api = SimpleNamespace(query_futures_exchange_info=endpoint.get)
    with pytest.raises(SystemExit) as exc:
        live._precheck_market_data_or_exit('testnet', api_factory=lambda: api)
    assert exc.value.code == 2
    assert f"BTCUSDT exchangeInfo status is not TRADING: '{status}'" in capsys.readouterr().err
    source = inspect.getsource(live.main)
    assert source.index('_precheck_market_data_or_exit(') < source.index('node = TradingNode(')


@pytest.mark.parametrize('status', ['TRADING_HALT', 'CLOSE'])
def test_main_refuses_bad_btc_before_node(status, monkeypatch, capsys):
    import sys
    import backend_nautilus.signals.strategy_loader as loader
    from nautilus_trader.adapters.binance.futures.http.market import BinanceFuturesExchangeInfoHttp
    from scripts import run_live_nautilus as live
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'fixture', '--testnet'])
    monkeypatch.setattr(live, '_load_dotenv', lambda *_: None)
    monkeypatch.setattr(live, '_find_strategy_file', lambda *_: 'fixture.yaml')
    monkeypatch.setattr(loader, 'load_loaded_strategy', lambda *_: SimpleNamespace(sha256='fixture'))
    for name in ('_reject_replay_only_depth_live', '_check_live_feed_coverage',
                 '_check_latency_receipt', '_check_robustness_receipt'):
        monkeypatch.setattr(live, name, lambda *a, **k: None)
    def must_not_reach(*args, **kwargs):
        raise AssertionError('precheck must run before session state and node')
    monkeypatch.setattr(live, '_read_crash_recovery_state', must_not_reach)
    async def method(*args):
        return json.dumps(dict(timezone='UTC', serverTime=0, rateLimits=[], exchangeFilters=[],
                               symbols=[_symbol('BTCUSDT', status)])).encode()
    monkeypatch.setattr(BinanceFuturesExchangeInfoHttp, '_method', method)
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    assert f"BTCUSDT exchangeInfo status is not TRADING: '{status}'" in capsys.readouterr().err


def test_runner_precheck_accepts_trading_and_other_unknown():
    import msgspec
    from nautilus_trader.adapters.binance.futures.http.market import BinanceFuturesExchangeInfoHttp
    from nautilus_trader.adapters.binance.futures.schemas.market import BinanceFuturesExchangeInfo
    from scripts import run_live_nautilus as live
    live._install_exchange_info_status_shim()
    endpoint = object.__new__(BinanceFuturesExchangeInfoHttp)
    endpoint._get_resp_decoder = msgspec.json.Decoder(BinanceFuturesExchangeInfo)
    async def method(*args):
        return json.dumps(dict(timezone='UTC', serverTime=0, rateLimits=[], exchangeFilters=[],
                               symbols=[_symbol('BTCUSDT', 'TRADING'), _symbol('OTHERUSDT', 'TRADING_HALT')])).encode()
    endpoint._method = method
    api = SimpleNamespace(query_futures_exchange_info=endpoint.get)
    assert live._precheck_market_data_or_exit('testnet', api_factory=lambda: api) is None


def test_anonymous_market_data_is_informational(caplog):
    from scripts import run_live_nautilus as live
    with caplog.at_level(logging.INFO):
        live._log_market_data_credentials(logging.getLogger('test.market'), None, None)
    assert 'anonymous' in caplog.text.lower()
    assert 'API_KEY' not in caplog.text
    assert all(record.levelno == logging.INFO for record in caplog.records)


def test_venue_usdt_account_balance():
    from scripts import run_live_nautilus as live
    class Account:
        base_currency = None
        def balance_total(self, currency):
            assert str(currency) == 'USDT'
            return SimpleNamespace(as_double=lambda: 123.0)
    portfolio = SimpleNamespace(account=lambda venue: Account(),
                                equity=lambda venue: SimpleNamespace(as_double=lambda: 125.0))
    result = live._read_real_account_status(SimpleNamespace(portfolio=portfolio), SimpleNamespace(venue='BINANCE'))
    assert result == {'balance': 123.0, 'equity': 125.0}


def test_account_error_warning_once_per_distinct_error(caplog):
    from scripts import run_live_nautilus as live
    class Portfolio:
        def account(self, venue):
            raise ValueError('account unavailable')
    strategy = SimpleNamespace(portfolio=Portfolio())
    for _ in range(2):
        assert live._read_real_account_status(strategy, SimpleNamespace(venue='BINANCE')) is None
    assert caplog.text.count('account unavailable') == 1


def test_venue_equity_currency_dict():
    from nautilus_trader.model.objects import Currency, Money
    from scripts import run_live_nautilus as live
    usdt = Currency.from_str('USDT')
    btc = Currency.from_str('BTC')
    account = SimpleNamespace(base_currency=None, balance_total=lambda currency: Money(123, currency))
    portfolio = SimpleNamespace(account=lambda venue: account,
        equity=lambda venue: {btc: Money(9, btc), usdt: Money(125, usdt)})
    assert live._read_real_account_status(SimpleNamespace(portfolio=portfolio), SimpleNamespace(venue='BINANCE')) == {'balance': 123.0, 'equity': 125.0}


def _real_position(side=None):
    from nautilus_trader.test_kit.providers import TestInstrumentProvider
    from nautilus_trader.test_kit.stubs.execution import TestExecStubs
    from nautilus_trader.test_kit.stubs.events import TestEventStubs
    from nautilus_trader.model.identifiers import PositionId
    from nautilus_trader.model.position import Position
    instrument = TestInstrumentProvider.btcusdt_perp_binance()
    order = TestExecStubs.market_order(instrument=instrument, order_side=side)
    fill = TestEventStubs.order_filled(order=order, instrument=instrument, position_id=PositionId('P-001'))
    return Position(instrument, fill)


def test_venue_position_uses_cache():
    from scripts import run_live_nautilus as live
    position = _real_position()
    node = SimpleNamespace(cache=SimpleNamespace(positions_open=lambda instrument_id: [position]))
    assert live._read_real_portfolio_position(node, position.instrument_id, raise_on_error=True) == {
        'side': 'LONG', 'qty': float(position.quantity), 'avg_price': float(position.avg_px_open)}


@pytest.mark.parametrize('side_name', ['BUY', 'SELL'])
def test_real_cache_position_side(side_name):
    from nautilus_trader.cache.cache import Cache
    from nautilus_trader.model.enums import OmsType, OrderSide
    from scripts import run_live_nautilus as live
    position = _real_position(getattr(OrderSide, side_name))
    cache = Cache()
    cache.add_position(position, OmsType.NETTING)
    result = live._read_real_portfolio_position(SimpleNamespace(cache=cache), position.instrument_id, raise_on_error=True)
    assert result == {'side': 'LONG' if side_name == 'BUY' else 'SHORT', 'qty': abs(float(position.signed_qty)), 'avg_price': float(position.avg_px_open)}


def test_mainnet_post_connect_preserves_tracked_position():
    from nautilus_trader.cache.cache import Cache
    from nautilus_trader.model.enums import OmsType
    from backend_nautilus.live.execution_gate import ExecutionGate
    from scripts import run_live_nautilus as live

    position = _real_position()
    cache = Cache()
    cache.add_position(position, OmsType.NETTING)
    venue_position = live._read_real_portfolio_position(
        SimpleNamespace(cache=cache), position.instrument_id, raise_on_error=True)
    gate = ExecutionGate(enabled=True, dry_run=False)
    strategy = SimpleNamespace(_config=SimpleNamespace(execution_gate=gate),
                               _current_position=venue_position)
    live._run_post_connect_position_check(
        SimpleNamespace(cache=cache), strategy, position.instrument_id, {'outcome': 'fresh_start'})
    assert gate.enabled is True
    assert gate._tripped is False
    assert strategy._post_connect_position_alert == {'action': 'noop', 'reason': 'position_tracked'}


def test_missing_cache_is_unknown():
    from scripts import run_live_nautilus as live
    assert live._read_real_portfolio_position(SimpleNamespace(), 'BTC') is None


@pytest.mark.parametrize('bad', [None, 42, 'not positions', pytest.param('mock', id='mock')])
def test_invalid_position_results_are_unknown(bad):
    from unittest.mock import MagicMock
    from scripts import run_live_nautilus as live
    result = MagicMock() if bad == 'mock' else bad
    node = SimpleNamespace(cache=SimpleNamespace(positions_open=lambda **kwargs: result))
    assert live._read_real_portfolio_position(node, 'BTC') is None


def test_mock_position_is_unknown():
    from unittest.mock import MagicMock
    from scripts import run_live_nautilus as live
    node = SimpleNamespace(cache=SimpleNamespace(positions_open=lambda **kwargs: [MagicMock()]))
    assert live._read_real_portfolio_position(node, 'BTC') is None


def test_cache_exception_is_unknown():
    from scripts import run_live_nautilus as live
    def fail(**kwargs):
        raise RuntimeError('cache failure')
    node = SimpleNamespace(cache=SimpleNamespace(positions_open=fail))
    assert live._read_real_portfolio_position(node, 'BTC') is None
    with pytest.raises(RuntimeError, match='cache failure'):
        live._read_real_portfolio_position(node, 'BTC', raise_on_error=True)


def test_other_instrument_position_is_unknown():
    from scripts import run_live_nautilus as live
    position = _real_position()
    node = SimpleNamespace(cache=SimpleNamespace(positions_open=lambda **kwargs: [position]))
    assert live._read_real_portfolio_position(node, 'OTHER') is None


def test_signature_retries_permission_error(tmp_path, monkeypatch):
    from scripts import run_live_nautilus as live
    from backend_nautilus.campaign import evidence_signing
    original = evidence_signing.os.replace
    attempts = []
    def flaky(source, destination):
        if str(destination).endswith('.sig'):
            attempts.append(1)
            if len(attempts) == 1:
                raise PermissionError('sharing violation')
        return original(source, destination)
    monkeypatch.setattr(evidence_signing.os, 'replace', flaky)
    path = tmp_path / 'snapshot.json'
    live._write_signed_session_snapshot(path, {}, logging.getLogger('test'), ('id', b'key'))
    assert len(attempts) == 2
    assert path.with_name(path.name + '.sig').is_file()
