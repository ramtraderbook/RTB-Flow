from __future__ import annotations

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.footprint_actor import (
    FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS,
    FootprintActor,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _make_actor() -> tuple[FootprintActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("FOOTPRINT-LIVE-001"), clock=clock)
    registry = RegistryAdapter()
    actor = FootprintActor(registry=registry, replay_start_ms=0)
    actor.register_base(
        portfolio=TestComponentStubs.portfolio(),
        msgbus=msgbus,
        cache=TestComponentStubs.cache(),
        clock=clock,
    )
    return actor, registry


def _tick(
    price: float,
    quantity: float = 1.0,
    *,
    buyer_aggressive: bool = True,
    ts_ms: int = 1_000,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(price)),
        size=Quantity.from_str(str(quantity)),
        aggressor_side=AggressorSide.BUYER if buyer_aggressive else AggressorSide.SELLER,
        trade_id=TradeId(str(ts_ms)),
        ts_event=ts_ms * 1_000_000,
        ts_init=ts_ms * 1_000_000,
    )


def _seed_five_bins(actor: FootprintActor, *, start_ms: int = 1_000) -> None:
    for idx in range(5):
        actor.on_trade_tick(_tick(84_000.0 + idx * 10.0, 1.0, ts_ms=start_ms + idx * 1_000))


def test_live_vpoc_publishes_before_bar_close() -> None:
    actor, registry = _make_actor()

    _seed_five_bins(actor)

    assert registry.get("footprint_vpoc_live_5m") == 84_000.0
    assert registry.get("footprint_poc_delta_live_5m") == 1.0
    assert registry.get("footprint_vpoc_5m") is None


def test_live_publication_uses_sim_time_throttle() -> None:
    actor, registry = _make_actor()
    _seed_five_bins(actor, start_ms=1_000)
    assert registry.get("footprint_vpoc_live_5m") == 84_000.0

    actor.on_trade_tick(_tick(84_100.0, 100.0, ts_ms=5_500))
    assert registry.get("footprint_vpoc_live_5m") == 84_000.0

    actor.on_trade_tick(_tick(84_100.0, 1.0, ts_ms=5_000 + FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS))
    assert registry.get("footprint_vpoc_live_5m") == 84_100.0


def test_intrabar_path_does_not_publish_closed_footprint_keys() -> None:
    actor, registry = _make_actor()

    _seed_five_bins(actor)

    assert registry.get("footprint_vpoc_5m") is None
    assert registry.get("footprint_profile_5m") is None
    assert registry.get("footprint_vah_5m") is None


def test_rich_live_profile_publishes_only_for_higher_timeframes() -> None:
    actor, registry = _make_actor()

    _seed_five_bins(actor)

    assert registry.get("footprint_live_profile_1h") is not None
    assert registry.get("footprint_live_profile_4h") is not None
    assert registry.get("footprint_live_profile_1D") is not None
    assert registry.get("footprint_live_profile_5m") is None
    assert registry.get("footprint_live_profile_15m") is None
