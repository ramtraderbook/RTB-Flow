from __future__ import annotations

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.imbalance_actor import (
    IMBALANCE_LIVE_PUBLISH_THROTTLE_MS,
    ImbalanceActor,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _make_actor() -> tuple[ImbalanceActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("IMBALANCE-LIVE-001"), clock=clock)
    registry = RegistryAdapter()
    actor = ImbalanceActor(registry=registry, replay_start_ms=0)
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


def _seed_five_bins(actor: ImbalanceActor, *, start_ms: int = 1_000) -> None:
    for idx in range(5):
        actor.on_trade_tick(_tick(84_000.0 + idx * 10.0, 1.0, ts_ms=start_ms + idx * 1_000))


def test_live_imbalance_keys_publish_before_bar_close() -> None:
    actor, registry = _make_actor()

    _seed_five_bins(actor)

    # NOTE: zone keys can legitimately hold value None (no zone detected) —
    # assert key PRESENCE via internal store, not `is not None`.
    for key in (
        "imbalance_stacked_buy_live_5m",
        "imbalance_stacked_sell_live_5m",
        "imbalance_stacked_buy_zone_live_5m",
        "imbalance_stacked_sell_zone_live_5m",
        "imbalance_dominant_live_5m",
        "imbalance_diagonal_buy_live_5m",
        "imbalance_diagonal_sell_live_5m",
    ):
        assert key in registry._store, f"missing key: {key}"

    assert registry.get("imbalance_stacked_buy_live_5m") is not None
    assert registry.get("imbalance_dominant_live_5m") is not None


def test_live_publication_uses_sim_time_throttle() -> None:
    actor, registry = _make_actor()
    _seed_five_bins(actor, start_ms=1_000)
    first_value = registry.get("imbalance_dominant_live_5m")
    assert first_value is not None

    # Within throttle window: another tick that could flip state must NOT re-publish.
    actor.on_trade_tick(_tick(84_100.0, 100.0, ts_ms=5_500, buyer_aggressive=False))
    assert registry.get("imbalance_dominant_live_5m") == first_value

    # After throttle window elapses: republish happens.
    actor.on_trade_tick(
        _tick(84_100.0, 1.0, ts_ms=5_000 + IMBALANCE_LIVE_PUBLISH_THROTTLE_MS, buyer_aggressive=False)
    )
    assert registry.get("imbalance_dominant_live_5m") is not None


def test_intrabar_path_does_not_publish_closed_imbalance_keys() -> None:
    actor, registry = _make_actor()

    _seed_five_bins(actor)

    assert registry.get("imbalance_stacked_buy_5m") is None
    assert registry.get("imbalance_stacked_sell_5m") is None
    assert registry.get("imbalance_dominant_5m") is None
    assert registry.get("imbalance_trend_5m") is None


def test_less_than_five_bins_does_not_publish_live_keys() -> None:
    actor, registry = _make_actor()

    for idx in range(3):
        actor.on_trade_tick(_tick(84_000.0 + idx * 10.0, 1.0, ts_ms=1_000 + idx * 1_000))

    assert registry.get("imbalance_stacked_buy_live_5m") is None
    assert registry.get("imbalance_dominant_live_5m") is None
