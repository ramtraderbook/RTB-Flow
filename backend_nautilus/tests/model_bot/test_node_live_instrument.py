"""Real node with a live-shaped instrument: precision 2, merge/cancel, 50 USDT orders."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest


def _ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def _live_shaped_instrument():
    """Binance's loader publishes price precision 2 and a 100 USDT minimum."""
    from nautilus_trader.model.instruments import CryptoPerpetual
    from nautilus_trader.model.objects import Price

    from backend_nautilus.data.catalog_helpers import make_instrument

    base = make_instrument(taker_fee=0.0005, maker_fee=0.0002)
    values = CryptoPerpetual.to_dict(base)
    values.update(price_precision=2, price_increment="0.10", max_price="809484.00", min_price="261.10")
    instrument = CryptoPerpetual.from_dict(values)
    assert instrument.price_precision == 2 and Price.from_str("0.10") == instrument.price_increment
    return instrument


def test_live_shaped_instrument_merges_reposts_and_fills_a_50_usdt_order(tmp_path):
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.live.node import TradingNode

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.model_bot.config import PaperPaths, default_bot_config
    from backend_nautilus.model_bot.sandbox import (
        SandboxLiveExecClientFactory,
        build_node_config,
        build_sandbox_client_config,
        get_active_client,
        set_active_client,
    )
    from backend_nautilus.model_bot.state import PaperStateStore
    from backend_nautilus.model_bot.strategy import ModelPaperStrategy
    from backend_nautilus.tests.model_bot.conftest import write_decision_source

    # Small sizes, without the floor: the node is what is tested here.
    cfg = default_bot_config(state_root=str(tmp_path / "paper"), accounts={"B": {
        "initial_capital": 250.0, "leverage": 3, "minimum_order_floor": False}})
    account = cfg.accounts["B"]
    store = PaperStateStore(PaperPaths.from_config(cfg, "B"))
    clock = {"ms": _ms("2026-12-26T12:00:00Z")}

    async def run():
        strategy = ModelPaperStrategy(
            bot_config=cfg, account=account, store=store,
            decision_source=tmp_path / "live", now_fn=lambda: clock["ms"],
            poll_interval_s=3600.0, funding_provider=lambda ts: 0.0,
        )
        node_config = build_node_config(
            "MODEL-PAPER-LIVE-SHAPE",
            build_sandbox_client_config(account, starting_balance=250.0),
            data_clients={}, log_level="ERROR",
        )
        node = TradingNode(config=node_config, loop=asyncio.get_running_loop())
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(make_instrument(taker_fee=0.0005, maker_fee=0.0002))
        node.trader.add_strategy(strategy)
        task = asyncio.create_task(node.run_async())
        await asyncio.sleep(0.3)
        client = get_active_client()
        live = _live_shaped_instrument()
        node.kernel.cache.add_instrument(live)
        client.on_data(live)

        async def feed(ts, price, side, size="1.000"):
            clock["ms"] = ts
            tick = TradeTick(
                instrument_id=live.id, price=live.make_price(price), size=live.make_qty(float(size)),
                aggressor_side=AggressorSide.BUYER if side == "B" else AggressorSide.SELLER,
                trade_id=TradeId(f"T{ts}"), ts_event=ts * 1_000_000, ts_init=ts * 1_000_000,
            )
            client.on_data(tick)
            strategy.on_trade_tick(tick)
            await asyncio.sleep(0.1)

        async def decide(decision, published, target, previous):
            write_decision_source(
                tmp_path / "live", decision_ts=decision, generated_at=published,
                target_exposure=target, previous_exposure=previous, append_history=True,
            )
            await feed(_ms(published), 50000.0, "B")
            strategy.poll_now()
            await asyncio.sleep(0.2)

        try:
            await decide("2026-12-26T12:00:00Z", "2026-12-26T12:12:00Z", 0.07, 0.0)
            assert strategy.session.state["open_order"]["quantity"] == pytest.approx(0.001)
            await decide("2026-12-26T16:00:00Z", "2026-12-26T16:12:00Z", 0.14, 0.07)
            state = strategy.session.state
            assert state["counters"]["orders_canceled"] == 1
            assert state["open_order"]["quantity"] == pytest.approx(0.002)
            await feed(_ms("2026-12-26T16:13:00Z"), 49960.0, "S")
            state = strategy.session.state
            assert state["position_qty"] == pytest.approx(0.002)
            assert state["counters"]["fees_usdt"] == pytest.approx(0.002 * 50000.0 * 0.0002)
            strategy.session.process_command("flatten", _ms("2026-12-26T16:14:00Z"))
            await feed(_ms("2026-12-26T16:14:01Z"), 50000.0, "S")
            await asyncio.sleep(0.2)
            state = strategy.session.state
            assert state["position_qty"] == pytest.approx(0.0)
            strategy.poll_now()
            assert strategy.session.state["status"] == "running"
        finally:
            await node.stop_async()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except Exception:
                task.cancel()
            set_active_client(None)

    asyncio.run(run())
