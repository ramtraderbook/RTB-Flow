from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.aggtrade_extras import AggTradeOrderFlowExtrasCalculator
from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import AggTradeOrderFlowExtrasActor
from backend_nautilus.registry.adapter import RegistryAdapter

DAY_MS = 86_400_000


def trade(quantity, day, sell=False):
    return {"price": 84000, "quantity": quantity, "is_buyer_maker": sell, "timestamp": day * DAY_MS}


def test_daily_anchor_converges_value_and_percentile_after_history_refills():
    continuous = AggTradeOrderFlowExtrasCalculator()
    fresh = AggTradeOrderFlowExtrasCalculator()
    continuous.add_trade(trade(25, 1))
    for i in range(600):
        event = trade(50, 2, sell=bool(i % 2))
        continuous.add_trade(event)
        fresh.add_trade(event)
    a, b = continuous.get_vpin_snapshot(), fresh.get_vpin_snapshot()
    for key in ("vpin_value", "vpin_imbalance", "vpin_percentile", "vpin_toxicity_active", "vpin_toxicity_level", "vpin_current_bucket_fill"):
        assert a[key] == b[key], key
    assert a["vpin_value"] == 1.0
    assert a["vpin_percentile"] == 0.0


def test_boundary_discards_partial_bucket_but_keeps_closed_history():
    calc = AggTradeOrderFlowExtrasCalculator()
    for _ in range(100):
        calc.add_trade(trade(50, 1))
    calc.add_trade(trade(25, 1))
    before = calc.get_vpin_snapshot()
    calc.add_trade(trade(10, 2, sell=True))
    after = calc.get_vpin_snapshot()
    assert after["vpin_bucket_count"] == 100
    assert after["vpin_current_bucket_fill"] == 0.2
    for key in ("vpin_value", "vpin_imbalance", "vpin_percentile", "vpin_toxicity_level"):
        assert after[key] == before[key]
    calc.add_trade(trade(40, 2, sell=True))
    assert calc.get_vpin_snapshot()["vpin_imbalance"] == 1.0


def make_actor():
    clock = TestClock()
    registry = RegistryAdapter()
    actor = AggTradeOrderFlowExtrasActor(registry=registry)
    actor.register_base(portfolio=TestComponentStubs.portfolio(),
                        msgbus=MessageBus(trader_id=TraderId("VPIN-001"), clock=clock),
                        cache=TestComponentStubs.cache(), clock=clock)
    return actor, registry


def tick(quantity, day, index, sell=False):
    ts = day * DAY_MS * 1_000_000 + index
    return TradeTick(instrument_id=InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
                     price=Price.from_str("84000.0"), size=Quantity.from_str(str(quantity)),
                     aggressor_side=AggressorSide.SELLER if sell else AggressorSide.BUYER,
                     trade_id=TradeId(str(ts)), ts_event=ts, ts_init=ts)


def test_actor_publishes_anchored_values_across_day_boundary():
    continuous, reg_a = make_actor()
    fresh, reg_b = make_actor()
    continuous.on_trade_tick(tick(25, 1, 0))
    for i in range(600):
        event = tick(50, 2, i, sell=bool(i % 2))
        continuous.on_trade_tick(event)
        fresh.on_trade_tick(event)
    for key in ("vpin_value", "vpin_imbalance", "vpin_percentile", "vpin_toxicity_level", "vpin_current_bucket_fill"):
        assert reg_a.get(key) == reg_b.get(key), key
    assert reg_a.get("vpin_value") == 1.0
    assert reg_a.get("vpin_percentile") == 0.0
