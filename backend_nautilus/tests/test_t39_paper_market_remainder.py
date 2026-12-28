"""T39 - a paper MARKET remainder that the Sandbox never ends must not block entries."""
from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests import test_event_trading_live as L


def _run(tmp_path, direction, *, stop_in_same_instant, entry_size=1000.0):
    from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.common.providers import InstrumentProvider
    from nautilus_trader.config import LiveDataClientConfig, TradingNodeConfig
    from nautilus_trader.live.data_client import LiveMarketDataClient
    from nautilus_trader.live.factories import LiveDataClientFactory
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.data import QuoteTick, TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import ClientId, InstrumentId, TraderId, TradeId, Venue

    from backend_nautilus.live.sandbox_factory import SandboxLiveExecClientFactory

    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    registry = RegistryAdapter()
    write = L._write_yaml

    def timed(*args, **kwargs):
        kwargs["extra"]["cooldown_seconds"] = 1
        kwargs["extra"]["exit_config"]["max_hold_seconds"] = 2
        write(*args, **kwargs)

    L._write_yaml = timed
    try:
        strat = L._make_sandbox_strategy(
            tmp_path, f"t39_{direction}_{stop_in_same_instant}", direction=direction,
            entry_order="market", mode="interval",
        )
    finally:
        L._write_yaml = write
    strat._config.registry = registry
    sign = 1 if direction == "LONG" else -1
    base = L._BASE_MS
    seen = {}

    class Client(LiveMarketDataClient):
        async def _connect(self):
            pass

        async def _disconnect(self):
            pass

        async def _subscribe_trade_ticks(self, command):
            if not getattr(self, "_started", False):
                self._started = True
                self.create_task(self._publish())

        async def _subscribe_quote_ticks(self, command):
            pass

        async def _unsubscribe_trade_ticks(self, command):
            pass

        async def _unsubscribe_quote_ticks(self, command):
            pass

        async def _subscribe_bars(self, command):
            pass

        async def _unsubscribe_bars(self, command):
            pass

        def quote(self, ms, mid, size):
            ts = (base + ms) * 1_000_000
            self._handle_data(QuoteTick(
                instrument_id=instrument.id,
                bid_price=instrument.make_price(mid - 0.5),
                ask_price=instrument.make_price(mid + 0.5),
                bid_size=instrument.make_qty(size), ask_size=instrument.make_qty(size),
                ts_event=ts, ts_init=ts,
            ))

        def trade(self, ms, price):
            ts = (base + ms) * 1_000_000
            self._handle_data(TradeTick(
                instrument_id=instrument.id, price=instrument.make_price(price),
                size=instrument.make_qty(0.001), aggressor_side=AggressorSide.BUYER,
                trade_id=TradeId(f"T39-{ms}"), ts_event=ts, ts_init=ts,
            ))

        async def step(self, ms, mid, size=1000.0):
            self.quote(ms, mid, size)
            await asyncio.sleep(0.005)
            self.trade(ms, mid)
            await asyncio.sleep(0.02)

        async def _publish(self):
            await asyncio.sleep(0.05)
            ms = 0
            while strat._native_open_trade is None and ms < 1_500:
                await self.step(ms, 50_000.0, entry_size)
                ms += 100
            held = float(strat._native_open_trade["entry_quantity"])
            thin = round(held / 2, 3)
            registry.set("entry_ready", False)
            seen["gate"] = False
            # Up to the time stop the book is thin: its close fills only half.
            while not any(o.order_type.name == "MARKET" and o.is_reduce_only
                          for o in self._cache.orders()) and ms < 5_000:
                await self.step(ms, 50_000.0, thin)
                ms += 100
            after = 50_000.0 - sign * 400.0 if stop_in_same_instant else 50_000.0
            if stop_in_same_instant:
                self.quote(ms, after, thin)
                await asyncio.sleep(0.05)
            for _ in range(10):
                ms += 100
                await self.step(ms, after)
            seen["working"] = [
                (o.order_type.name, o.status.name, str(o.leaves_qty))
                for o in self._cache.orders_open() if o.order_type.name == "MARKET"
            ]
            ms += 5_000
            seen["gate"] = True
            for _ in range(15):
                ms += 100
                await self.step(ms, after)
            seen["done"] = True

    class Factory(LiveDataClientFactory):
        @staticmethod
        def create(loop, name, config, msgbus, cache, clock, **kwargs):
            return Client(
                loop=loop, client_id=ClientId(name), venue=Venue("BINANCE"), msgbus=msgbus,
                cache=cache, clock=clock, instrument_provider=InstrumentProvider(), config=config,
            )

    class Publisher(Actor):
        def on_start(self):
            self.subscribe_trade_ticks(InstrumentId.from_str("BTCUSDT-PERP.BINANCE"))

        def on_trade_tick(self, tick):
            registry.set("ohlcv_close", float(tick.price))
            registry.set("entry_ready", seen.get("gate", True))

    async def main():
        loop = asyncio.get_running_loop()
        node = TradingNode(loop=loop, config=TradingNodeConfig(
            trader_id=TraderId("LIVE-T39-001"),
            logging=LoggingConfig(log_level="ERROR"),
            data_clients={"BINANCE": LiveDataClientConfig()},
            exec_clients={"BINANCE": SandboxExecutionClientConfig(
                venue="BINANCE", oms_type="NETTING", account_type="MARGIN",
                base_currency="USDT", starting_balances=["100000 USDT"],
                default_leverage=Decimal("5"), bar_execution=False, trade_execution=False,
            )},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.2,
        ))
        node.add_data_client_factory("BINANCE", Factory)
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(instrument)
        node.trader.add_actor(Publisher())
        node.trader.add_strategy(strat)
        nodes.append(node)
        task = asyncio.create_task(node.run_async())
        try:
            deadline = loop.time() + 12.0
            while loop.time() < deadline and "done" not in seen:
                await asyncio.sleep(0.05)
            seen["rows"] = [dict(r) for r in strat.native_trade_history]
            seen["refused"] = dict(strat._entry_refusals_by_reason)
            await node.stop_async()
            await asyncio.wait_for(task, timeout=5.0)
        finally:
            if not task.done():
                task.cancel()

    nodes = []
    try:
        asyncio.run(main())
    finally:
        for node in nodes:
            node.dispose()
    return seen


@pytest.mark.parametrize("stop_in_same_instant", [True, False])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_thin_book_close_leaves_no_order_and_entries_come_back(
    tmp_path, direction, stop_in_same_instant,
):
    seen = _run(tmp_path, direction, stop_in_same_instant=stop_in_same_instant)
    assert seen.get("done"), seen
    assert seen["working"] == [], seen
    assert "entry_deferred_protective" not in seen["refused"], seen["refused"]
    rows = seen["rows"]
    entries = list(dict.fromkeys(str(r["entry_client_order_id"]) for r in rows))
    assert len(entries) == 2, rows
    first = [r for r in rows if str(r["entry_client_order_id"]) == entries[0]]
    assert all(r["status"] == "CLOSED" for r in first), first
    assert sum(float(r["exit_fill_quantity"]) for r in first) == pytest.approx(0.1)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_thin_book_entry_leaves_no_order_and_is_closed_in_full(tmp_path, direction):
    seen = _run(tmp_path, direction, stop_in_same_instant=False, entry_size=0.05)
    assert seen.get("done"), seen
    assert seen["working"] == [], seen
    rows = seen["rows"]
    entries = list(dict.fromkeys(str(r["entry_client_order_id"]) for r in rows))
    assert len(entries) == 2, rows
    first = [r for r in rows if str(r["entry_client_order_id"]) == entries[0]]
    assert all(r["status"] == "CLOSED" for r in first), first
    assert sum(float(r["exit_fill_quantity"]) for r in first) == pytest.approx(0.05)
