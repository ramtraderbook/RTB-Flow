from __future__ import annotations

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import Bar, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.aggtrade_extras import (
    AggTradeOrderFlowExtrasCalculator,
    POI_MAX_ZONES,
)
from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import (
    AggTradeOrderFlowExtrasActor,
    _make_bar_type_agg,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _trade(price: float, quantity: float, *, buyer_aggressive: bool) -> dict:
    return {
        "price": price,
        "quantity": quantity,
        "is_buyer_maker": not buyer_aggressive,
    }


def _make_actor() -> tuple[AggTradeOrderFlowExtrasActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("AGG-FOOTPRINT-001"), clock=clock)
    registry = RegistryAdapter()
    actor = AggTradeOrderFlowExtrasActor(registry=registry)
    actor.register_base(
        portfolio=TestComponentStubs.portfolio(),
        msgbus=msgbus,
        cache=TestComponentStubs.cache(),
        clock=clock,
    )
    return actor, registry


def _tick(
    price: float,
    quantity: float,
    *,
    buyer_aggressive: bool,
    ts_ns: int = 1_000_000_000,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(price)),
        size=Quantity.from_str(str(quantity)),
        aggressor_side=AggressorSide.BUYER if buyer_aggressive else AggressorSide.SELLER,
        trade_id=TradeId(str(ts_ns)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _bar(tf: str = "5m", ts_ns: int = 300_000_000_000) -> Bar:
    bar_type = _make_bar_type_agg(INSTRUMENT_ID, tf)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str("84000"),
        high=Price.from_str("84100"),
        low=Price.from_str("84000"),
        close=Price.from_str("84050"),
        volume=Quantity.from_str("1.0"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def test_poi_keys_are_none_before_first_period_close() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    snap = calc.get_all_indicators()

    assert snap["poi_buy_zones_5m"] is None
    assert snap["poi_sell_zones_5m"] is None
    assert snap["poi_buy_count_5m"] is None
    assert snap["poi_sell_count_5m"] is None
    assert snap["unfinished_auction_high_5m"] is None
    assert snap["unfinished_auction_low_5m"] is None


def test_poi_detects_dominant_buy_and_sell_zones() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()
    for level in range(10):
        calc.add_trade(_trade(84_000.0 + level * 10.0, 0.5, buyer_aggressive=True))
        calc.add_trade(_trade(84_000.0 + level * 10.0, 0.5, buyer_aggressive=False))
    calc.add_trade(_trade(84_050.0, 5.0, buyer_aggressive=True))
    calc.add_trade(_trade(84_080.0, 4.0, buyer_aggressive=False))

    snap = calc.close_period("5m")

    assert snap["poi_buy_count_5m"] == 1
    assert snap["poi_sell_count_5m"] == 1
    assert snap["poi_buy_zones_5m"][0]["price"] == 84_050.0
    assert snap["poi_sell_zones_5m"][0]["price"] == 84_080.0
    assert snap["poi_nearest_buy_5m"] == 84_050.0
    assert snap["poi_nearest_sell_5m"] == 84_080.0


def test_poi_after_first_close_uses_empty_lists_when_no_zones() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()
    for level in range(4):
        calc.add_trade(_trade(84_000.0 + level * 10.0, 0.5, buyer_aggressive=True))
        calc.add_trade(_trade(84_000.0 + level * 10.0, 0.5, buyer_aggressive=False))

    snap = calc.close_period("5m")

    assert snap["poi_buy_zones_5m"] == []
    assert snap["poi_sell_zones_5m"] == []
    assert snap["poi_buy_count_5m"] == 0
    assert snap["poi_sell_count_5m"] == 0
    assert snap["poi_nearest_buy_5m"] is None
    assert snap["poi_nearest_sell_5m"] is None


def test_poi_zones_are_bounded_and_deterministically_sorted() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()
    for level in range(80):
        calc.add_trade(_trade(83_000.0 + level * 10.0, 0.1, buyer_aggressive=True))
    for level in range(30):
        calc.add_trade(_trade(84_000.0 + level * 10.0, 0.1, buyer_aggressive=False))
        calc.add_trade(_trade(84_000.0 + level * 10.0, 10.0 + level, buyer_aggressive=True))

    snap = calc.close_period("5m")
    zones = snap["poi_buy_zones_5m"]

    assert len(zones) == POI_MAX_ZONES
    assert zones[0]["price"] == 84_290.0
    assert zones[-1]["price"] == 84_100.0


def test_unfinished_auction_detects_two_sided_high_and_low() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()
    calc.add_trade(_trade(84_000.0, 1.0, buyer_aggressive=True))
    calc.add_trade(_trade(84_000.0, 1.0, buyer_aggressive=False))
    calc.add_trade(_trade(84_100.0, 2.0, buyer_aggressive=True))
    calc.add_trade(_trade(84_100.0, 1.5, buyer_aggressive=False))

    snap = calc.close_period("5m")

    assert snap["unfinished_auction_low_5m"] is True
    assert snap["unfinished_auction_low_price_5m"] == 84_000.0
    assert snap["unfinished_auction_high_5m"] is True
    assert snap["unfinished_auction_high_price_5m"] == 84_100.0


def test_unfinished_auction_false_on_clean_exhaustion() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()
    calc.add_trade(_trade(84_000.0, 1.0, buyer_aggressive=False))
    calc.add_trade(_trade(84_100.0, 2.0, buyer_aggressive=True))

    snap = calc.close_period("5m")

    assert snap["unfinished_auction_low_5m"] is False
    assert snap["unfinished_auction_low_price_5m"] is None
    assert snap["unfinished_auction_high_5m"] is False
    assert snap["unfinished_auction_high_price_5m"] is None


def test_empty_period_close_publishes_none_for_unfinished_auction() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    snap = calc.close_period("5m")

    assert snap["unfinished_auction_high_5m"] is None
    assert snap["unfinished_auction_low_5m"] is None
    assert snap["unfinished_auction_high_price_5m"] is None
    assert snap["unfinished_auction_low_price_5m"] is None


def test_actor_publishes_poi_and_unfinished_auction_on_bar_close() -> None:
    actor, registry = _make_actor()
    for level in range(5):
        actor.on_trade_tick(_tick(84_000.0 + level * 10.0, 0.2, buyer_aggressive=True))
        actor.on_trade_tick(_tick(84_000.0 + level * 10.0, 0.2, buyer_aggressive=False))
    actor.on_trade_tick(_tick(84_100.0, 5.0, buyer_aggressive=True))
    actor.on_trade_tick(_tick(84_100.0, 1.0, buyer_aggressive=False))

    actor.on_bar(_bar("5m"))

    assert registry.get("unfinished_auction_low_5m") is True
    assert registry.get("unfinished_auction_high_5m") is True
    assert registry.get("unfinished_auction_low_price_5m") == 84_000.0
    assert registry.get("unfinished_auction_high_price_5m") == 84_100.0
    assert registry.get("poi_buy_count_5m") == 1
    assert registry.get("poi_buy_zones_5m")[0]["price"] == 84_100.0
