"""T12: production Binance futures client comes from the RTB subclass factory."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

from nautilus_trader.adapters.binance.common.enums import (
    BinanceAccountType,
    BinanceEnvironment,
    BinanceKeyType,
)
from nautilus_trader.adapters.binance.config import BinanceExecClientConfig
from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.common.providers import InstrumentProvider
from nautilus_trader.model.identifiers import TraderId

import backend_nautilus.live.binance_exec_client as BEC


def test_factory_returns_the_rtb_futures_execution_client(monkeypatch):
    monkeypatch.setattr(BEC, "_resolve_environment", lambda environment: environment)
    monkeypatch.setattr(BEC, "get_api_key", lambda *a, **k: "key")
    monkeypatch.setattr(BEC, "get_api_secret", lambda *a, **k: "secret")
    monkeypatch.setattr(
        BEC, "get_cached_binance_http_client",
        lambda *a, **k: MagicMock(),
    )
    monkeypatch.setattr(BEC, "get_ws_base_url", lambda *a, **k: "ws://example")
    provider = InstrumentProvider()
    monkeypatch.setattr(
        BEC, "get_cached_binance_futures_instrument_provider",
        lambda *a, **k: provider,
    )
    config = BinanceExecClientConfig(
        account_type=BinanceAccountType.USDT_FUTURES,
        key_type=BinanceKeyType.HMAC,
        environment=BinanceEnvironment.TESTNET,
    )
    loop = asyncio.new_event_loop()
    clock = TestClock()
    bus = MessageBus(trader_id=TraderId("T12-FACTORY-001"), clock=clock)
    cache = Cache()
    try:
        client = BEC.RTBBinanceExecClientFactory.create(
            loop=loop, name="T12", config=config,
            msgbus=bus, cache=cache, clock=clock,
        )
        assert isinstance(client, BEC.RTBBinanceFuturesExecutionClient)
        assert type(client) is BEC.RTBBinanceFuturesExecutionClient
    finally:
        loop.close()


def test_runner_intrabar_real_venue_lanes_use_the_rtb_exec_factory():
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "run_live_nautilus.py"
    src = path.read_text(encoding="utf-8")
    assert src.count("RTBBinanceExecClientFactory, _captured_exec_clients,") == 1
    assert "BinanceLiveExecClientFactory, _captured_exec_clients," not in src
    assert "_stock_factory" not in src


def test_trading_node_builder_accepts_the_rtb_factory_directly():
    """T18: a real (offline) TradingNode build registers the RTB client."""
    import asyncio

    from nautilus_trader.adapters.binance.config import (
        BinanceDataClientConfig,
        BinanceExecClientConfig,
        BinanceInstrumentProviderConfig,
    )
    from nautilus_trader.adapters.binance.factories import BinanceLiveDataClientFactory
    from nautilus_trader.config import LoggingConfig, TradingNodeConfig
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.identifiers import TraderId

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        node = TradingNode(config=TradingNodeConfig(
            trader_id=TraderId("T18-FACTORY-NODE"),
            data_clients={"BINANCE": BinanceDataClientConfig(
                account_type=BinanceAccountType.USDT_FUTURES,
                use_agg_trade_ticks=True,
                environment=BinanceEnvironment.TESTNET,
            )},
            exec_clients={"BINANCE": BinanceExecClientConfig(
                account_type=BinanceAccountType.USDT_FUTURES,
                environment=BinanceEnvironment.TESTNET,
                api_key="offline-key",
                api_secret="offline-secret",
                futures_leverages={"BTCUSDT": 1},
                use_reduce_only=True,
                instrument_provider=BinanceInstrumentProviderConfig(
                    load_ids=frozenset({"BTCUSDT-PERP.BINANCE"}),
                ),
            )},
            logging=LoggingConfig(log_level="ERROR"),
        ))
        node.add_data_client_factory("BINANCE", BinanceLiveDataClientFactory)
        node.add_exec_client_factory("BINANCE", BEC.RTBBinanceExecClientFactory)
        node.build()
        engine = node.kernel.exec_engine
        assert [str(cid) for cid in engine.registered_clients] == ["BINANCE"]
        client = next(iter(engine._clients.values()))
        assert type(client) is BEC.RTBBinanceFuturesExecutionClient
    finally:
        asyncio.set_event_loop(None)
        loop.close()


def test_both_factories_are_real_live_exec_client_factories():
    """T18: the builder rejects any factory that is not a LiveExecClientFactory."""
    import inspect

    from nautilus_trader.live.factories import LiveExecClientFactory

    from scripts.run_live_nautilus import _capturing_exec_client_factory

    assert issubclass(BEC.RTBBinanceExecClientFactory, LiveExecClientFactory)
    wrapper = _capturing_exec_client_factory(BEC.RTBBinanceExecClientFactory, [])
    assert issubclass(wrapper, LiveExecClientFactory)
    # The builder injects the portfolio only for this exact class name; our
    # wrappers must never accidentally match it (they do not take portfolio).
    assert wrapper.__name__ != "SandboxLiveExecClientFactory"
    # TradingNodeBuilder calls factory.create(**factory_kws) with these exact
    # keyword names; the RTB factory must accept them.
    params = list(inspect.signature(BEC.RTBBinanceExecClientFactory.create).parameters)
    assert params == ["loop", "name", "config", "msgbus", "cache", "clock"]
