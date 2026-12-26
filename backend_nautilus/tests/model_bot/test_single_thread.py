"""The poll must run on the node's event loop, never on the clock's timer thread."""
from __future__ import annotations

import asyncio
import threading

from backend_nautilus.tests.model_bot.conftest import make_config


def test_timer_poll_runs_on_the_event_loop_thread(tmp_path):
    from nautilus_trader.live.node import TradingNode

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.model_bot.sandbox import (
        SandboxLiveExecClientFactory,
        build_node_config,
        build_sandbox_client_config,
        set_active_client,
    )
    from backend_nautilus.model_bot.state import PaperStateStore
    from backend_nautilus.model_bot.strategy import ModelPaperStrategy

    cfg = make_config(tmp_path)
    account = cfg.accounts["A"]
    seen: list[int] = []

    class Probe(ModelPaperStrategy):
        def poll_now(self, now_ms=None):
            seen.append(threading.get_ident())
            super().poll_now(now_ms)

    async def run():
        strategy = Probe(
            bot_config=cfg, account=account, store=PaperStateStore(cfg.account_paths("A")),
            decision_source=tmp_path / "live", poll_interval_s=0.05,
            funding_provider=lambda ts: 0.0,
        )
        node = TradingNode(
            config=build_node_config(
                "MODEL-PAPER-THREAD",
                build_sandbox_client_config(account, starting_balance=10000.0),
                data_clients={}, log_level="ERROR",
            ),
            loop=asyncio.get_running_loop(),
        )
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(make_instrument(taker_fee=0.0005, maker_fee=0.0002))
        node.trader.add_strategy(strategy)
        task = asyncio.create_task(node.run_async())
        try:
            await asyncio.sleep(0.6)
        finally:
            await node.stop_async()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except Exception:
                task.cancel()
            set_active_client(None)
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert len(seen) >= 3
    assert set(seen) == {loop_thread}
