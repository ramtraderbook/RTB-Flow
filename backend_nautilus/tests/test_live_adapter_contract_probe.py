import asyncio
import hashlib
import json
import logging
import sys
from types import SimpleNamespace as NS

import pytest
from nautilus_trader.accounting.accounts.margin import MarginAccount
from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment
from nautilus_trader.adapters.binance.futures.http.account import BinanceFuturesAlgoOrderHttp
from nautilus_trader.adapters.binance.futures.http.market import BinanceFuturesExchangeInfoHttp
from nautilus_trader.adapters.binance.futures.providers import BinanceFuturesInstrumentProvider
from nautilus_trader.adapters.binance.http import client as binance_client
from nautilus_trader.adapters.binance.spot.http.market import BinanceSpotExchangeInfoHttp
from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import LiveClock, MessageBus, TestClock
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.model.currencies import BTC, USDT
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.events import AccountState
from nautilus_trader.model.identifiers import AccountId, InstrumentId, PositionId, TraderId
from nautilus_trader.model.objects import AccountBalance, Money
from nautilus_trader.model.position import Position
from nautilus_trader.portfolio.portfolio import Portfolio
from nautilus_trader.test_kit.providers import TestInstrumentProvider
from nautilus_trader.test_kit.stubs.events import TestEventStubs
from nautilus_trader.test_kit.stubs.execution import TestExecStubs

from backend_nautilus.campaign import evidence_signing
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.signals import strategy_loader
from scripts import run_live_nautilus as live


ID = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')


def symbol(name, status):
    return dict(symbol=name, pair=name, status=status, contractType='PERPETUAL',
                deliveryDate=0, onboardDate=0, maintMarginPercent='0', requiredMarginPercent='0',
                baseAsset=name[:-4], quoteAsset='USDT', marginAsset='USDT', pricePrecision=2,
                quantityPrecision=3, baseAssetPrecision=8, quotePrecision=8, underlyingType='COIN',
                underlyingSubType=[], triggerProtect='0', liquidationFee='0', marketTakeBound='0',
                orderTypes=[], timeInForce=[], filters=[
                    dict(filterType='PRICE_FILTER', tickSize='0.1', minPrice='1', maxPrice='1000000'),
                    dict(filterType='LOT_SIZE', stepSize='0.001', minQty='0.001', maxQty='100')])


@pytest.fixture
def exchange(monkeypatch):
    state = NS(status='TRADING', failure=None, urls=[])

    def body():
        return json.dumps(dict(timezone='UTC', serverTime=0, rateLimits=[], exchangeFilters=[],
                               symbols=[symbol('ETHUSDT', 'TRADING_HALT'),
                                        symbol('BTCUSDT', state.status),
                                        symbol('SOLUSDT', 'SETTLING'),
                                        symbol('XRPUSDT', 'UNLISTED_STATUS')])).encode()

    state.body = body

    async def request(method, *, url, **kwargs):
        assert method == binance_client.HttpMethod.GET and url.endswith('/fapi/v1/exchangeInfo'), url
        state.urls.append(url)
        if state.failure == 'timeout':
            raise TimeoutError()
        if state.failure == '503':
            return NS(status=503, headers={}, body=b'Service Unavailable')
        return NS(status=200, headers={}, body=body())

    monkeypatch.setattr(binance_client, 'HttpClient', lambda **kw: NS(request=request))
    return state


def test_futures_provider_and_shim_scope(exchange, monkeypatch):
    cls = BinanceFuturesExchangeInfoHttp
    monkeypatch.setattr(cls, 'get', cls.get)
    monkeypatch.setattr(cls, '_rtb_status_shim', False, raising=False)
    others = BinanceSpotExchangeInfoHttp.get, BinanceFuturesAlgoOrderHttp.post
    clock = LiveClock()
    client = binance_client.BinanceHttpClient(clock, None, None, 'https://demo-fapi.binance.com')
    provider = BinanceFuturesInstrumentProvider(client, clock)
    # 1.231 natively recognizes TRADING_HALT. The independent precheck below
    # still rejects every non-TRADING BTC status before a node is constructed.
    endpoint = provider._http_market._endpoint_futures_exchange_info
    known_body = exchange.body().replace(b'UNLISTED_STATUS', b'CLOSE')
    assert endpoint._get_resp_decoder.decode(known_body).symbols[0].status.value == 'TRADING_HALT'
    live._install_exchange_info_status_shim()
    patched = cls.get
    live._install_exchange_info_status_shim()
    assert cls.get is patched
    asyncio.run(provider.load_ids_async([ID]))
    assert provider.find(ID).raw_symbol.value == 'BTCUSDT'
    info = asyncio.run(provider._http_market.query_futures_exchange_info())
    assert [s.status.value for s in info.symbols] == ['TRADING_HALT', 'TRADING', 'SETTLING', 'CLOSE']
    assert others == (BinanceSpotExchangeInfoHttp.get, BinanceFuturesAlgoOrderHttp.post)


@pytest.mark.parametrize(('lane', 'host'), [
    ([], 'fapi.binance.com'), (['--testnet'], 'demo-fapi.binance.com'),
    (['--testnet-exec', '--session-id', 'contract-probe'], 'demo-fapi.binance.com'),
    (['--real', '--session-id', 'contract-probe'], 'fapi.binance.com'),
])
@pytest.mark.parametrize('bad_status', ['TRADING_HALT', 'UNLISTED_STATUS', 'SETTLING'])
def test_bad_btc_refused_before_node(exchange, monkeypatch, capsys, lane, host, bad_status):
    from nautilus_trader.live import node
    exchange.status = bad_status
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'fixture', *lane])
    monkeypatch.setattr(live, '_load_dotenv', lambda *_: None)
    monkeypatch.setattr(live, '_find_strategy_file', lambda *_: 'fixture.yaml')
    monkeypatch.setattr(strategy_loader, 'load_loaded_strategy', lambda *_: NS(sha256='fixture', strategies=[]))
    for name in ('_reject_replay_only_depth_live', '_check_live_feed_coverage',
                 '_check_latency_receipt', '_check_robustness_receipt'):
        monkeypatch.setattr(live, name, lambda *a, **k: None)
    monkeypatch.setattr(node, 'TradingNode', lambda *a, **k: pytest.fail('reached TradingNode'))
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    assert exchange.urls == [f'https://{host}/fapi/v1/exchangeInfo']
    assert capsys.readouterr().err.rstrip() == (
        'ERROR: Binance market-data precheck failed: ValueError: '
        f'BTCUSDT exchangeInfo status is not TRADING: {bad_status!r}')


@pytest.mark.parametrize(('failure', 'message'), [
    ('timeout', 'TimeoutError: '), ('503', 'BinanceServerError: Service Unavailable'),
])
def test_precheck_transport_failure(exchange, capsys, failure, message):
    exchange.failure = failure
    with pytest.raises(SystemExit) as exc:
        live._precheck_market_data_or_exit(BinanceEnvironment.TESTNET)
    assert exc.value.code == 2
    assert capsys.readouterr().err == f'ERROR: Binance market-data precheck failed: {message}\n'


@pytest.fixture
def venue_node():
    account_id = AccountId('BINANCE-001')
    account = MarginAccount(AccountState(account_id, AccountType.MARGIN, None, True, [
        AccountBalance(Money(n, c), Money(0, c), Money(n, c)) for n, c in [(7, BTC), (321, USDT)]
    ], [], {}, UUID4(), 0, 0))
    cache = Cache()
    cache.add_account(account)
    clock = TestClock()
    portfolio = Portfolio(MessageBus(TraderId('PROBE-001'), clock), cache, clock)
    return NS(cache=cache, portfolio=portfolio)


def test_real_portfolio_balance(venue_node, caplog):
    assert live._read_real_account_status(venue_node, ID) == {'balance': 321, 'equity': 321}

    class Broken:
        def account(self, venue):
            raise ValueError('probe balance read failure')

    for _ in range(8):
        assert live._read_real_account_status(NS(portfolio=Broken()), ID) is None
    assert sum('probe balance read failure' in r.message for r in caplog.records) == 1


def test_missing_or_empty_cache(venue_node):
    assert live._read_real_portfolio_position(venue_node, ID, raise_on_error=True) is None
    with pytest.raises(RuntimeError, match='^venue position cache unavailable$'):
        live._read_real_portfolio_position(NS(), ID, raise_on_error=True)


@pytest.fixture
def populated_venue_node(venue_node):
    instrument = TestInstrumentProvider.btcusdt_perp_binance()
    order = TestExecStubs.market_order(instrument=instrument, quantity=instrument.make_qty(0.01))
    fill = TestEventStubs.order_filled(order, instrument, account_id=AccountId('BINANCE-001'),
                                     last_px=instrument.make_price(60000), commission=Money(0, USDT),
                                     position_id=PositionId('BINANCE-PROBE'))
    position = Position(instrument, fill)
    assert position.is_long
    venue_node.cache.add_position(position, OmsType.NETTING)
    return venue_node


def test_real_cache_long_side(populated_venue_node):
    assert live._read_real_portfolio_position(populated_venue_node, ID, raise_on_error=True) == {
        'side': 'LONG', 'qty': 0.01, 'avg_price': 60000.0}


def test_mainnet_post_connect_blocks_untracked_position(populated_venue_node):
    gate = ExecutionGate(enabled=True, dry_run=False)
    strategy = NS(_config=NS(execution_gate=gate))
    live._run_post_connect_position_check(populated_venue_node, strategy, ID, {'outcome': 'fresh_start'})
    assert (gate.enabled, gate._tripped, strategy._post_connect_position_alert['reason']) == (
        False, True, 'untracked_open_position')


@pytest.mark.parametrize('persistent', [False, True])
def test_signature_retry(tmp_path, monkeypatch, caplog, persistent):
    path = tmp_path / 'snapshot.json'
    signing_key = ('a' * 16, b'isolated-signing-probe')
    monkeypatch.setattr(evidence_signing, 'load_key', lambda: signing_key)
    original = evidence_signing.os.replace
    calls = []

    def replace(src, dst):
        if str(dst).endswith('.sig'):
            calls.append(dst)
            if persistent or len(calls) == 1:
                raise PermissionError(13, 'probe access denied')
        return original(src, dst)

    monkeypatch.setattr(evidence_signing.os, 'replace', replace)
    logger = logging.getLogger('live.publisher.contract')
    live._write_signed_session_snapshot(path, {'probe': 1}, logger, signing_key, final=True)
    if persistent:
        assert len(calls) == 3
        diagnostic = json.loads(path.with_suffix('.json.signing_error.json').read_bytes())
        assert diagnostic['snapshot_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert 'probe access denied' in diagnostic['error']
        assert sum('Could not sign session snapshot' in r.message for r in caplog.records) == 1
        assert not path.with_suffix('.json.sig').exists()
    else:
        assert len(calls) == 2
        assert evidence_signing.verify_snapshot(path) == (True, None)


def test_market_data_message(caplog):
    with caplog.at_level(logging.INFO):
        live._log_market_data_credentials(logging.getLogger('probe.market'), None, None)
        live._log_market_data_credentials(logging.getLogger('probe.market'), 'key', 'secret')
    assert caplog.record_tuples == [('probe.market', logging.INFO,
        'Connecting to public Binance market data anonymously; no credentials required.')]


def test_mainnet_gate_still_blocks_after_trading_precheck(exchange, monkeypatch, caplog):
    from nautilus_trader.live import node
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'fixture', '--real',
                                     '--session-id', 'contract-probe'])
    monkeypatch.setattr(live, '_load_dotenv', lambda *_: None)
    monkeypatch.setattr(live, '_find_strategy_file', lambda *_: 'fixture.yaml')
    monkeypatch.setattr(strategy_loader, 'load_loaded_strategy', lambda *_: NS(sha256='fixture', strategies=[]))
    for name in ('_reject_replay_only_depth_live', '_check_live_feed_coverage',
                 '_check_latency_receipt', '_check_robustness_receipt'):
        monkeypatch.setattr(live, name, lambda *a, **k: None)
    monkeypatch.setenv('BINANCE_API_KEY', 'probe-only-key')
    monkeypatch.setenv('BINANCE_API_SECRET', 'probe-only-secret')
    monkeypatch.setenv('MAINNET_EXEC_ENABLED', 'false')
    monkeypatch.setattr(live, '_build_actors_and_strategy', lambda **kw: ([], NS()))
    monkeypatch.setattr(node, 'TradingNode', lambda *a, **k: pytest.fail('reached TradingNode'))
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    assert exchange.urls == ['https://fapi.binance.com/fapi/v1/exchangeInfo']
    assert "MAINNET BLOCK: MAINNET_EXEC_ENABLED is not 'true'." in caplog.text


def test_flat_after_native_close(populated_venue_node):
    from nautilus_trader.model.enums import OrderSide
    node = populated_venue_node
    pos, = node.cache.positions_open(instrument_id=ID)
    instrument = TestInstrumentProvider.btcusdt_perp_binance()
    order = TestExecStubs.market_order(
        instrument=instrument, order_side=OrderSide.SELL, quantity=pos.quantity)
    pos.apply(TestEventStubs.order_filled(
        order, instrument, last_px=instrument.make_price(60001),
        commission=Money(0, USDT), position_id=pos.id))
    node.cache.update_position(pos)
    assert pos.is_closed
    assert live._read_real_portfolio_position(node, ID, raise_on_error=True) is None
