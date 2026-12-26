"""End-to-end real Nautilus sandbox node: open, increase, reduce, flip, close.

Synthetic trades are fed through the real ModelPaperExecutionClient and
ModelPaperStrategy on a TradingNode. Numbers are checked by hand.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal

import pytest


def _ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def test_e2e_open_increase_reduce_flip_close_hand_calculation(tmp_path):
    from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.live.config import TradingNodeConfig
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import InstrumentId, TradeId, TraderId

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.model_bot.config import default_bot_config, PaperPaths
    from backend_nautilus.model_bot.sandbox import (
        SandboxLiveExecClientFactory,
        get_active_client,
        set_active_client,
    )
    from backend_nautilus.model_bot.session import PaperSession
    from backend_nautilus.model_bot.state import PaperStateStore
    from backend_nautilus.model_bot.strategy import ModelPaperStrategy
    from backend_nautilus.tests.model_bot.conftest import FakePort, write_decision_source

    cfg = default_bot_config(
        state_root=str(tmp_path / "paper"),
        decision_source=str(tmp_path / "live"),
    )
    acc = cfg.accounts["A"]
    paths = PaperPaths.from_config(cfg, "A")
    store = PaperStateStore(paths)
    now_box = {"ms": _ms("2026-12-26T12:00:00Z")}
    instrument = make_instrument(taker_fee=cfg.taker_fee, maker_fee=cfg.maker_fee)

    class NodePort(FakePort):
        """Real execution port backed by the Nautilus strategy."""

        def __init__(self, strategy):
            super().__init__()
            self.strategy = strategy

        def submit_limit(self, **kwargs):
            super().submit_limit(**kwargs)
            self.strategy._submit_limit_from_session(**kwargs)

        def submit_market(self, **kwargs):
            super().submit_market(**kwargs)
            self.strategy._submit_market_from_session(**kwargs)

        def cancel(self, client_order_id):
            super().cancel(client_order_id)
            self.strategy._cancel_from_session(client_order_id)

    async def run():
        strategy_ref = {}
        session_holder = {}

        class EagerPort:
            def __init__(self):
                self.strategy = None

            def submit_limit(self, *, client_order_id, side, quantity, price, tags=()):
                self.strategy._submit_limit_from_session(
                    client_order_id=client_order_id, side=side,
                    quantity=quantity, price=price, tags=tags,
                )

            def submit_market(self, *, client_order_id, side, quantity, tags=()):
                self.strategy._submit_market_from_session(
                    client_order_id=client_order_id, side=side,
                    quantity=quantity, tags=tags,
                )

            def cancel(self, client_order_id):
                self.strategy._cancel_from_session(client_order_id)

            def adjust_cash(self, delta_usdt, ts_ms=None):
                self.strategy._adjust_cash_from_session(delta_usdt)

            def prepare_restore(self, price, quantity):
                pass

        port = EagerPort()
        session = PaperSession(
            cfg, acc, store, port,
            now_fn=lambda: now_box["ms"],
            funding_provider=lambda ts_ms: 0.0,
        )
        port.strategy = None  # set after strategy construction
        strategy = ModelPaperStrategy(
            bot_config=cfg,
            account=acc,
            store=store,
            decision_source=tmp_path / "live",
            session=session,
            port=port,
            now_fn=lambda: now_box["ms"],
            poll_interval_s=3600.0,
        )
        port.strategy = strategy
        # replace session port reference to EagerPort wrapped with strategy
        session.port = port

        node_cfg = TradingNodeConfig(
            trader_id=TraderId("MODEL-PAPER-E2E"),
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
        node = TradingNode(config=node_cfg)
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(instrument)
        node.trader.add_strategy(strategy)
        task = asyncio.create_task(node.run_async())
        await asyncio.sleep(0.3)
        client = get_active_client()

        async def feed(ts_ms, price, side, size, tid):
            now_box["ms"] = ts_ms
            t = ts_ms * 1_000_000
            tick = TradeTick(
                instrument_id=instrument.id,
                price=instrument.make_price(price),
                size=instrument.make_qty(float(size)),
                aggressor_side=AggressorSide.BUYER if side == "B" else AggressorSide.SELLER,
                trade_id=TradeId(tid),
                ts_event=t,
                ts_init=t,
            )
            client.on_data(tick)
            strategy.on_trade_tick(tick)
            await asyncio.sleep(0.12)

        def write_dec(decision_ts, generated_at, target, previous):
            write_decision_source(
                tmp_path / "live",
                decision_ts=decision_ts,
                generated_at=generated_at,
                target_exposure=target,
                previous_exposure=previous,
                append_history=True,
            )

        async def decision_stage(decision_ts, generated_at, now_iso, target, previous, price, through_price, side):
            write_dec(decision_ts, generated_at, target, previous)
            await feed(_ms(now_iso), price, "B" if price >= 0 else "S", 0.010, "px-" + now_iso)
            strategy.poll_now()
            await asyncio.sleep(0.15)
            # through by more than 0.5 bps in the needed direction
            await feed(_ms(now_iso) + 5000, through_price, side, 1.0, "thr-" + now_iso)
            await asyncio.sleep(0.20)

        try:
            # Stage 1: open long 0.2 exposure @ 50000
            await decision_stage(
                "2026-12-26T12:00:00Z", "2026-12-26T12:12:00Z",
                "2026-12-26T12:20:00Z", 0.20, 0.0, 50000.0, 49970.0, "S",
            )
            st = strategy.session.state
            assert st["position_qty"] == pytest.approx(0.04)
            assert st["cash_usdt"] == pytest.approx(10000.0 - 0.04 * 50000 * 0.0002)

            # Stage 2: increase to 0.4 @ 51000 (equity before fill = 10039.6)
            # target qty floor(0.4*10039.6/51000, .001) = 0.079; delta 0.039
            await decision_stage(
                "2026-12-26T16:00:00Z", "2026-12-26T16:12:00Z",
                "2026-12-26T16:20:00Z", 0.40, 0.20, 51000.0, 50970.0, "S",
            )
            cash2 = 9999.6 - 0.039 * 51000 * 0.0002
            avg2 = (0.04 * 50000 + 0.039 * 51000) / 0.079
            st = strategy.session.state
            assert st["position_qty"] == pytest.approx(0.079)
            assert st["avg_entry_price"] == pytest.approx(avg2)
            assert st["cash_usdt"] == pytest.approx(cash2)

            # Stage 3: reduce to 0.1 @ 50000 -> desired floor(0.1*9961.2124/50000)=0.02
            # close 0.059; realized 0.059*(50000-avg2); fee 0.59
            await decision_stage(
                "2026-12-26T20:00:00Z", "2026-12-26T20:12:00Z",
                "2026-12-26T20:20:00Z", 0.10, 0.40, 50000.0, 50030.0, "B",
            )
            realized3 = 0.059 * (50000.0 - avg2)
            cash3 = cash2 + realized3 - 0.059 * 50000 * 0.0002
            st = strategy.session.state
            assert st["position_qty"] == pytest.approx(0.02)
            assert st["avg_entry_price"] == pytest.approx(avg2)
            assert st["cash_usdt"] == pytest.approx(cash3)

            # Stage 4: flip to -0.3 @ 48000 -> equity=9922.62..., desired -0.062; delta -0.082
            await decision_stage(
                "2026-12-27T00:00:00Z", "2026-12-27T00:12:00Z",
                "2026-12-27T00:20:00Z", -0.30, 0.10, 48000.0, 48030.0, "B",
            )
            realized4 = 0.02 * (48000.0 - avg2)
            cash4 = cash3 + realized4 - 0.082 * 48000 * 0.0002
            st = strategy.session.state
            assert st["position_qty"] == pytest.approx(-0.062)
            assert st["avg_entry_price"] == pytest.approx(48000.0)
            assert st["cash_usdt"] == pytest.approx(cash4)

            # Stage 5: close to 0 @ 47000 -> buy 0.062; short realized +62; fee 0.5828
            await decision_stage(
                "2026-12-27T04:00:00Z", "2026-12-27T04:12:00Z",
                "2026-12-27T04:20:00Z", 0.0, -0.30, 47000.0, 46970.0, "S",
            )
            cash5 = cash4 + 0.062 * (48000.0 - 47000.0) - 0.062 * 47000 * 0.0002
            st = strategy.session.state
            assert st["position_qty"] == pytest.approx(0.0)
            assert st["avg_entry_price"] == pytest.approx(0.0)
            assert st["cash_usdt"] == pytest.approx(cash5)
            assert st["equity"] == pytest.approx(cash5)
            assert st["open_order"] is None
            assert st["counters"]["decisions_received"] == 5
            assert st["counters"]["decisions_matched"] == 5
            assert st["counters"]["orders_posted"] == 5
            assert st["counters"]["orders_filled"] == 5
            assert st["counters"]["orders_partially_filled"] == 0
            assert st["counters"]["fills_count"] == 5
            fees = (
                0.04 * 50000 + 0.039 * 51000 + 0.059 * 50000 + 0.082 * 48000 + 0.062 * 47000
            ) * 0.0002
            assert st["counters"]["fees_usdt"] == pytest.approx(fees)
            # Shadow account also ends flat with taker fees.
            assert st["shadow"]["position_qty"] == pytest.approx(0.0)
            assert st["shadow"]["fees_usdt"] > st["counters"]["fees_usdt"]
            assert st["shadow"]["last_decision_ts_ms"] == _ms("2026-12-27T04:00:00Z")
        finally:
            await node.stop_async()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except Exception:
                task.cancel()
            set_active_client(None)

    asyncio.run(run())
