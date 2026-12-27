"""T31: every wrapper binds on the REAL library classes (no doubles), offline.

Only the transport is replaced, before any client is built, so nothing can leave
the process.  Lanes: paper data client, testnet intrabar exec client, stock
bar_close exec client.
"""
import ast
import asyncio
import inspect
import textwrap

import pytest
from nautilus_trader.adapters.binance.common.enums import (
    BinanceAccountType, BinanceEnvironment,
)
from nautilus_trader.adapters.binance.config import (
    BinanceDataClientConfig, BinanceExecClientConfig,
)
from nautilus_trader.adapters.binance.factories import (
    BinanceLiveDataClientFactory, BinanceLiveExecClientFactory,
)
from nautilus_trader.adapters.binance.futures.execution import BinanceFuturesExecutionClient
from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import LiveClock, MessageBus
from nautilus_trader.model.identifiers import ClientOrderId, TraderId

from backend_nautilus.live import binance_exec_client as bec
from backend_nautilus.live import mass_status, user_stream


class _Offline:
    """Stands for the Rust HTTP transport; every request is recorded."""

    requests: list = []

    def __init__(self, *args, **kwargs):
        pass

    async def request(self, *args, **kwargs):
        url = kwargs.get("url") or next(a for a in args if str(a).startswith("http"))
        _Offline.requests.append(url)
        return type("R", (), {
            "status": 400, "headers": {},
            "body": b'{"code": -2013, "msg": "no order"}',
        })()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    from nautilus_trader.adapters.binance import execution, factories
    from nautilus_trader.adapters.binance.websocket import user
    from nautilus_trader.adapters.binance.http import client as http_client

    monkeypatch.setattr(http_client, "HttpClient", _Offline)
    # The venue double replaces this class for the whole process: put it back.
    monkeypatch.setattr(execution, "BinanceUserDataWebSocketClient", user.BinanceUserDataWebSocketClient)
    _Offline.requests = []
    factories.get_cached_binance_http_client.cache_clear()
    yield
    factories.get_cached_binance_http_client.cache_clear()


@pytest.fixture
def loop():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield loop
    loop.close()
    asyncio.set_event_loop(None)


def _deps():
    clock = LiveClock()
    return dict(msgbus=MessageBus(TraderId("T-001"), clock), cache=Cache(), clock=clock)


def _exec(loop, lane):
    config = BinanceExecClientConfig(
        api_key="offline-key", api_secret="offline-secret",
        account_type=BinanceAccountType.USDT_FUTURES,
        environment=BinanceEnvironment.TESTNET,
    )
    factory = (
        bec.RTBBinanceExecClientFactory if lane == "intrabar"
        else BinanceLiveExecClientFactory
    )
    client = factory.create(loop=loop, name="BINANCE", config=config, **_deps())
    if lane == "bar_close":
        assert type(client) is BinanceFuturesExecutionClient
        assert bec.install_stock_futures_authoritative_lookup(client)
    return client


LANES = pytest.mark.parametrize("lane", ["intrabar", "bar_close"])


def _self_names(function):
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    stored = {
        n.attr for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)
    }
    return {
        n.attr for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
        and n.value.id == "self"
    } - stored


def test_every_name_a_bound_method_uses_exists_on_the_stock_client(loop):
    client = _exec(loop, "bar_close")
    bound = {
        name: getattr(client, name) for name in dir(bec.RTBBinanceFuturesExecutionClient)
        if name in vars(client) and inspect.isfunction(
            vars(bec.RTBBinanceFuturesExecutionClient).get(name),
        )
    }
    assert "_rtb_measure_offset" in bound and "generate_order_status_report" in bound
    missing = {
        (name, attr)
        for name, method in bound.items()
        for attr in _self_names(method.__func__)
        if not hasattr(client, attr)
    }
    assert not missing


@LANES
def test_clock_offset_is_measured_and_signs_account_requests(loop, lane):
    client = _exec(loop, lane)

    async def server_time():
        return client._clock.timestamp_ms() - 750

    client._http_market.request_server_time = server_time
    assert loop.run_until_complete(client.rtb_refresh_clock_offset())
    assert client.rtb_clock_offset_ms() == pytest.approx(750, abs=100)
    account = client._futures_http_account
    local = client._clock.timestamp_ms()
    assert int(account._timestamp()) == pytest.approx(local - 750, abs=100)


@LANES
def test_lookup_runs_the_real_adapter_path(loop, lane):
    client = _exec(loop, lane)
    command = type("C", (), dict(
        client_order_id=ClientOrderId("O-1"), venue_order_id=None,
        instrument_id=__import__(
            "nautilus_trader.model.identifiers", fromlist=["InstrumentId"],
        ).InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
    ))()
    assert client._lookup_key(command) == "c:O-1"
    assert loop.run_until_complete(client.generate_order_status_report(command)) is None
    assert client.rtb_lookup_authority("O-1") == "absent"
    paths = [u.split("?")[0].rsplit("/", 1)[-1] for u in _Offline.requests]
    assert paths == ["order", "algoOrder"], _Offline.requests


@LANES
@pytest.mark.parametrize("offset,extra_ms", [(0.0, 0), (None, 5_000)])
def test_submit_path_sets_the_final_absence_deadline(loop, lane, offset, extra_ms):
    client = _exec(loop, lane)
    client._rtb_clock_offset_ms = offset
    order = type("O", (), {"client_order_id": ClientOrderId("O-9")})()
    sent = []

    async def submit(order, *args):
        sent.append(order)

    # The same wrapper the adapter's dispatch table now holds.
    wrapped = client._rtb_track_submit(submit)
    before = bec.age_ms(client._clock)
    loop.run_until_complete(wrapped(order, None))
    expected = before + client._recv_window + 1_000 + extra_ms
    assert client._rtb_submit_deadlines["O-9"] == pytest.approx(expected, abs=200)
    assert sent == [order]
    assert all(
        f.__qualname__.startswith("RTBBinanceFuturesExecutionClient._rtb_track_submit")
        for f in client._submit_order_method.values()
    )


@LANES
def test_session_hooks_bind_on_the_real_exec_client(loop, lane):
    client = _exec(loop, lane)
    assert mass_status.query_accounts(client)
    with mass_status._record_query_failures(client) as failures:
        assert not failures
        assert callable(client._futures_http_account.query_futures_position_risk)
    restore = mass_status._serialise_generate_mass_status(client, asyncio.Lock())
    restore()
    ws = client._ws_client
    assert type(ws).__module__.startswith("nautilus_trader")
    original = ws._handle_stream_message
    watcher = user_stream.UserStreamWatcher(ws, loop=loop)
    assert ws._handle_stream_message is not original
    assert ws._handle_stream_message._rtb_watcher_wrapped
    assert ws._on_resubscribe == watcher._adapter_hook
    for name in (
        "_is_recovery_failed", "_stream_client", "_subscription_id",
        "_use_rest_listen_key", "_recovery_lock", "_cancel_keepalive",
        "_disconnect_stream", "disconnect", "_client", "_subscribe_rest",
    ):
        assert hasattr(ws, name), name
    for name in ("_submit_order", "_http_account", "generate_order_status_report"):
        assert hasattr(client, name), name  # armed maker guard
    assert hasattr(client._http_account, "query_order")


def test_market_resubscriber_binds_on_the_real_paper_data_client(loop):
    config = BinanceDataClientConfig(
        api_key="offline-key", api_secret="offline-secret",
        account_type=BinanceAccountType.USDT_FUTURES,
    )
    client = BinanceLiveDataClientFactory.create(
        loop=loop, name="BINANCE", config=config, **_deps(),
    )
    sockets = [
        getattr(client, name) for name in ("_ws_client", "_ws_public_client")
        if getattr(client, name, None) is not None
    ]
    assert sockets
    for ws in sockets:
        deliver = ws._handler
        hook = user_stream.MarketStreamResubscriber(ws)
        assert ws._handler is not deliver
        assert ws._resubscribe_client == hook._resubscribe


def test_maker_guard_keeps_its_lookup_wrapper_after_the_session_install(loop):
    import scripts.run_live_nautilus as runner

    client = _exec(loop, "bar_close")
    client._submit_order = client._submit_order  # real bound method
    engine = type("E", (), dict(
        _loop=loop, _routing_map={}, _handle_event_with_tracking=lambda *a: None,
        _reconcile_order_report=lambda *a: None,
    ))()
    from nautilus_trader.model.identifiers import Venue
    engine._routing_map[Venue("BINANCE")] = client
    runner._install_armed_maker_guard(engine, object())
    guard = client.generate_order_status_report
    assert guard.__qualname__.startswith("_install_live_maker_rejection_guard")
    # The later install for the periodic reads must not replace the wrapper.
    assert bec.install_stock_futures_authoritative_lookup(client)
    assert client.generate_order_status_report is guard


@LANES
@pytest.mark.parametrize("post_only,asked", [(True, False), (False, True)])
def test_unknown_submit_leaves_a_post_only_entry_to_the_maker_guard(
    loop, lane, post_only, asked, monkeypatch,
):
    client = _exec(loop, lane)
    noted, refused = [], []
    client.rtb_note_unknown_submit = noted.append
    monkeypatch.setattr(
        bec, "_BASE_GENERATE_ORDER_REJECTED", lambda *a: refused.append(a),
    )
    from nautilus_trader.common.factories import OrderFactory
    from nautilus_trader.model.enums import OrderSide
    from nautilus_trader.model.identifiers import InstrumentId, StrategyId
    from nautilus_trader.model.objects import Price, Quantity

    order = OrderFactory(
        TraderId("T-001"), StrategyId("S-001"), LiveClock(),
    ).limit(
        InstrumentId.from_str("BTCUSDT-PERP.BINANCE"), OrderSide.BUY,
        Quantity.from_str("0.001"), Price.from_str("50000.0"),
        post_only=post_only, client_order_id=ClientOrderId("O-1"),
    )
    client._cache.add_order(order)
    client.generate_order_rejected(
        None, None, ClientOrderId("O-1"), "{'code': -1007}", 0,
    )
    assert bool(noted) is asked and bool(refused) is not asked


def test_hung_reopening_does_not_stop_the_venue_read_heartbeat(loop, monkeypatch):
    client = _exec(loop, "intrabar")
    beats = []
    watcher = user_stream.UserStreamWatcher(
        client._ws_client, loop=loop, poll_interval_s=0.02,
        on_heartbeat=lambda: beats.append(1),
    )

    async def hung(now=None):
        await loop.create_future()

    async def scenario():
        monkeypatch.setattr(watcher, "poll_once", hung)
        task = watcher.start()
        await asyncio.sleep(0.3)
        watcher.stop()
        await asyncio.gather(task, return_exceptions=True)

    loop.run_until_complete(scenario())
    assert len(beats) >= 3
