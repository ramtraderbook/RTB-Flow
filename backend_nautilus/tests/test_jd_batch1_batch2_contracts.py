from __future__ import annotations

from datetime import datetime, timezone

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor
from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_delta_parity import _make_bar, _make_tick
from backend_nautilus.tests.test_level_rejection_parity import _start_actor as _start_lr_actor


def test_level_rejection_publishes_timeframe_aliases() -> None:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("LR-Alias-001"), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = LevelRejectionActor(registry=registry)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    _start_lr_actor(actor)

    registry.set("footprint_vpoc_1h", 90_000.0)
    registry.set("vwap_session", 90_100.0)
    ts_ns = int(datetime(2026, 3, 10, 1, 0, tzinfo=timezone.utc).timestamp() * 1e9)
    actor.on_bar(_make_bar(ts_ns, "1h", 90_000.0))
    actor.on_trade_tick(_make_tick(ts_ns + int(5e9), price=90_000.0, size=40.0, aggressor=AggressorSide.BUYER, trade_id=1))

    assert registry.get("level_rejection_watching_5m") == registry.get("level_rejection_watching")
    assert registry.get("level_rejection_watch_type_4h") == registry.get("level_rejection_watch_type")


def test_footprint_actor_publishes_naked_vpoc_contract_keys() -> None:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("FP-Contract-001"), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = FootprintActor(registry=registry, replay_start_ms=0)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    actor.on_start()

    close_dt = datetime(2026, 3, 10, 0, 0, tzinfo=timezone.utc)
    actor._calc.naked_vpoc_tracker.add_vpoc("1h", 90_500.0, 10.0, close_dt)
    actor._calc.open_period("1h", int(close_dt.timestamp() * 1000))
    actor._calc.add_trade({"timestamp": int(close_dt.timestamp() * 1000), "price": 90_100.0, "quantity": 1.0, "is_buyer_maker": False})

    bar_close_ns = int(datetime(2026, 3, 10, 1, 0, tzinfo=timezone.utc).timestamp() * 1e9)
    actor.on_bar(_make_bar(bar_close_ns, "1h", 90_100.0))

    assert registry.get("naked_vpoc_count_1h") >= 1
    assert registry.get("naked_vpoc_nearest_above_1h") == 90_500.0
