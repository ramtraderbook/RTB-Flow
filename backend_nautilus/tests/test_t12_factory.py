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
    assert src.count("RTBBinanceExecClientFactory, _captured_exec_clients,") == 2
    assert "BinanceLiveExecClientFactory, _captured_exec_clients," not in src
