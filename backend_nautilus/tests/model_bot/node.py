"""Drive the real strategy and sandbox client on a TradingNode with synthetic trades."""
from __future__ import annotations

import asyncio

from backend_nautilus.tests.model_bot.conftest import make_config, write_decision_source
from backend_nautilus.tests.model_bot.venue import iso


class Rig:
    def __init__(self, strategy, client, instrument, clock, source):
        self.strategy, self.client, self.instrument = strategy, client, instrument
        self.clock, self.source = clock, source

    @property
    def state(self):
        return self.strategy.session.state

    async def trade(self, at, price, size=1.0, side="S"):
        from nautilus_trader.model.data import TradeTick
        from nautilus_trader.model.enums import AggressorSide
        from nautilus_trader.model.identifiers import TradeId

        self.clock["ms"] = max(self.clock["ms"], at)
        tick = TradeTick(
            instrument_id=self.instrument.id, price=self.instrument.make_price(price),
            size=self.instrument.make_qty(float(size)),
            aggressor_side=AggressorSide.BUYER if side == "B" else AggressorSide.SELLER,
            trade_id=TradeId(f"T{at}-{price}"), ts_event=at * 1_000_000, ts_init=at * 1_000_000,
        )
        self.client.on_data(tick)
        self.strategy.on_trade_tick(tick)
        await asyncio.sleep(0.05)

    async def decide(self, at, target, price=50000.0):
        seen = at + 720_000
        write_decision_source(self.source, decision_ts=iso(at), generated_at=iso(seen),
                              target_exposure=target, append_history=True)
        await self.trade(seen, price)
        self.strategy.poll_now()
        await asyncio.sleep(0.1)

    async def command(self, name, at):
        self.clock["ms"] = at
        self.strategy.session.process_command(name, at)
        await asyncio.sleep(0.1)


def run_node(tmp_path, script, *, account="A", start_ms):
    """Run ``await script(rig)`` on a fresh node; returns the strategy's session."""
    from nautilus_trader.live.node import TradingNode

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.model_bot.sandbox import (
        SandboxLiveExecClientFactory, build_node_config, build_sandbox_client_config,
        get_active_client, set_active_client,
    )
    from backend_nautilus.model_bot.state import PaperStateStore
    from backend_nautilus.model_bot.strategy import ModelPaperStrategy

    cfg = make_config(tmp_path)
    acc = cfg.accounts[account]
    clock = {"ms": start_ms}
    instrument = make_instrument(taker_fee=cfg.taker_fee, maker_fee=cfg.maker_fee)
    box = {}

    async def run():
        strategy = ModelPaperStrategy(
            bot_config=cfg, account=acc, store=PaperStateStore(cfg.account_paths(account)),
            decision_source=tmp_path / "live", now_fn=lambda: clock["ms"],
            poll_interval_s=3600.0, funding_provider=lambda ts: 0.0,
        )
        box["session"] = strategy.session
        node = TradingNode(
            config=build_node_config(
                "MODEL-PAPER-RIG",
                build_sandbox_client_config(acc, starting_balance=acc.initial_capital),
                data_clients={}, log_level="ERROR"),
            loop=asyncio.get_running_loop(),
        )
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(instrument)
        node.trader.add_strategy(strategy)
        task = asyncio.create_task(node.run_async())
        await asyncio.sleep(0.3)
        try:
            rig = Rig(strategy, get_active_client(), instrument, clock, tmp_path / "live")
            await script(rig)
            box["engine_qty"] = float(strategy.portfolio.net_position(instrument.id) or 0.0)
        finally:
            await node.stop_async()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except Exception:
                task.cancel()
            set_active_client(None)

    asyncio.run(run())
    return box["session"], box["engine_qty"]
