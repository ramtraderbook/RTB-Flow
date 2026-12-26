"""Real Nautilus sandbox matching overrides: touch vs through, partials, fees."""
from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest


def _run_node_probe(orders_spec, tick_script, *, maker_fee=0.0002, taker_fee=0.0005):
    """Run a real TradingNode with the model paper sandbox client and a tiny strategy."""
    from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.live.config import TradingNodeConfig
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide, OrderSide
    from nautilus_trader.model.identifiers import ClientOrderId, InstrumentId, TradeId, TraderId
    from nautilus_trader.model.objects import Quantity
    from nautilus_trader.trading.config import StrategyConfig
    from nautilus_trader.trading.strategy import Strategy

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.model_bot.sandbox import (
        SandboxLiveExecClientFactory,
        set_active_client,
    )

    instrument = make_instrument(taker_fee=taker_fee, maker_fee=maker_fee)
    captured: dict = {}

    class ProbeStrategy(Strategy):
        def __init__(self):
            super().__init__(StrategyConfig(strategy_id="MODEL-PAPER-PROBE"))
            self.instrument = None
            self.fills: list[dict] = []
            self.events: list[str] = []

        def on_start(self):
            self.instrument = self.cache.instrument(InstrumentId.from_str("BTCUSDT-PERP.BINANCE"))
            self.post([o for o in orders_spec if not o.get("manual")])

        def post(self, orders):
            for order in orders:
                side = OrderSide.BUY if order["side"] == "BUY" else OrderSide.SELL
                o = self.order_factory.limit(
                    self.instrument.id,
                    side,
                    self.instrument.make_qty(order["qty"]),
                    self.instrument.make_price(order["price"]),
                    time_in_force=__import__(
                        "nautilus_trader.model.enums", fromlist=["TimeInForce"]
                    ).TimeInForce.GTC,
                    post_only=True,
                    client_order_id=ClientOrderId(order["cid"]),
                )
                self.submit_order(o)

        def on_order_filled(self, event):
            self.fills.append(
                {
                    "cid": str(event.client_order_id),
                    "price": float(event.last_px),
                    "qty": float(event.last_qty),
                    "liquidity": getattr(event.liquidity_side, "name", str(event.liquidity_side)),
                    "commission": float(event.commission.as_double()),
                }
            )

        def on_order_accepted(self, event):
            self.events.append("ACC:" + str(event.client_order_id))

        def on_order_rejected(self, event):
            self.events.append("REJ:" + str(event.reason))

        def on_order_canceled(self, event):
            self.events.append("CXL:" + str(event.client_order_id))

    async def run():
        cfg = TradingNodeConfig(
            trader_id=TraderId("MODEL-PAPER-TEST"),
            exec_clients={
                "BINANCE": SandboxExecutionClientConfig(
                    venue="BINANCE",
                    oms_type="NETTING",
                    account_type="MARGIN",
                    base_currency="USDT",
                    starting_balances=["10000 USDT"],
                    default_leverage=Decimal("1"),
                    bar_execution=False,
                    trade_execution=False,
                )
            },
            logging=LoggingConfig(log_level="ERROR"),
            timeout_connection=2.0,
            timeout_disconnection=2.0,
            timeout_post_stop=0.2,
        )
        node = TradingNode(config=cfg)
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(instrument)
        strat = ProbeStrategy()
        node.trader.add_strategy(strat)
        task = asyncio.create_task(node.run_async())
        await asyncio.sleep(0.3)
        from backend_nautilus.model_bot.sandbox import get_active_client

        client = get_active_client()
        try:
            for step in tick_script:
                if step[0] == "submit":
                    strat.post([o for o in orders_spec if o.get("manual")])
                    await asyncio.sleep(0.1)
                    continue
                if step[0] == "sleep":
                    await asyncio.sleep(step[1])
                    continue
                if step[0] == "tick":
                    _, ms, px, side, size, tid = step
                    t = ms * 1_000_000
                    tick = TradeTick(
                        instrument_id=instrument.id,
                        price=instrument.make_price(px),
                        size=instrument.make_qty(float(size)),
                        aggressor_side=AggressorSide.BUYER if side == "B" else AggressorSide.SELLER,
                        trade_id=TradeId(tid),
                        ts_event=t,
                        ts_init=t,
                    )
                    client.on_data(tick)
                    await asyncio.sleep(0.06)
                elif step[0] == "accepted_wait":
                    await asyncio.sleep(0.05)
            captured["fills"] = list(strat.fills)
            captured["events"] = list(strat.events)
        finally:
            await node.stop_async()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except Exception:
                task.cancel()
            set_active_client(None)

    asyncio.run(run())
    return captured


def test_sandbox_touch_does_not_fill_and_through_fills_at_limit_maker_fee_partial():
    out = _run_node_probe(
        [{"cid": "LIM-1", "side": "BUY", "qty": 0.100, "price": 49900.0}],
        [
            ("tick", 1000, 50000.0, "B", 0.010, "t0"),
            ("sleep", 0.1),
            ("tick", 2000, 49900.0, "S", 0.010, "t1"),   # touch only -> no fill
            ("sleep", 0.1),
            ("tick", 3000, 49897.5, "S", 0.020, "t2"),   # through 0.5 bps inclusive -> 0.020
            ("sleep", 0.1),
            ("tick", 4000, 49890.0, "S", 0.050, "t3"),   # through -> 0.050 partial
            ("sleep", 0.1),
            ("tick", 5000, 49890.0, "S", 0.100, "t4"),   # through -> remaining 0.030
        ],
    )
    fills = out["fills"]
    assert len(fills) == 3
    assert all(f["price"] == pytest.approx(49900.0) for f in fills)
    assert all(f["liquidity"] == "MAKER" for f in fills)
    assert [f["qty"] for f in fills] == pytest.approx([0.02, 0.05, 0.03])
    assert sum(f["qty"] for f in fills) == pytest.approx(0.1)
    # 0.02% maker fee on 49900 * qty
    assert fills[0]["commission"] == pytest.approx(0.02 * 49900.0 * 0.0002)
    assert fills[1]["commission"] == pytest.approx(0.05 * 49900.0 * 0.0002)
    assert fills[2]["commission"] == pytest.approx(0.03 * 49900.0 * 0.0002)


def test_sandbox_sell_limit_through_rule_symmetric():
    out = _run_node_probe(
        [{"cid": "LIM-S", "side": "SELL", "qty": 0.050, "price": 50000.0}],
        [
            ("tick", 1000, 49900.0, "B", 0.010, "t0"),
            ("sleep", 0.1),
            ("tick", 2000, 50000.0, "B", 0.020, "t1"),   # touch -> no fill
            ("sleep", 0.1),
            ("tick", 3000, 50002.5, "B", 0.030, "t2"),   # through 0.5bps inclusive
        ],
    )
    fills = out["fills"]
    assert len(fills) == 1
    assert fills[0]["price"] == pytest.approx(50000.0)
    assert fills[0]["qty"] == pytest.approx(0.03)
    assert fills[0]["liquidity"] == "MAKER"
    assert fills[0]["commission"] == pytest.approx(0.03 * 50000.0 * 0.0002)


def test_trade_executed_before_the_order_was_posted_never_fills_it():
    out = _run_node_probe(
        [{"cid": "LIM-L", "side": "BUY", "qty": 0.010, "price": 49900.0, "manual": True}],
        [
            ("tick", 10_000, 50000.0, "B", 0.010, "t0"),
            ("sleep", 0.5),
            ("submit",),
            ("tick", 10_200, 49800.0, "S", 1.000, "late"),   # happened before posting
            ("sleep", 0.1),
        ],
    )
    assert out["fills"] == []
    out = _run_node_probe(
        [{"cid": "LIM-N", "side": "BUY", "qty": 0.010, "price": 49900.0, "manual": True}],
        [
            ("tick", 10_000, 50000.0, "B", 0.010, "t0"),
            ("sleep", 0.5),
            ("submit",),
            ("tick", 12_000, 49800.0, "S", 1.000, "next"),
            ("sleep", 0.1),
        ],
    )
    assert [f["qty"] for f in out["fills"]] == [pytest.approx(0.010)]
