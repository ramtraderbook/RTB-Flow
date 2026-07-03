"""NATIVE-CLOSE-* synthetic-tick guard parity for AggTradeOrderFlowExtrasActor
(VPIN), DeltaActor, and CVDActor.

FootprintActor/ImbalanceActor/TradeVelocityActor already guard synthetic
reduce-only bracket-exit fills (trade_id starting with "NATIVE-CLOSE-") out
of their calculators — those ticks are execution plumbing, not market
activity. These 3 raw-tick actors lacked the same guard (JD integral W1),
letting synthetic exit fills contaminate VPIN/Delta/CVD state (and, for
Delta, the transitively-derived Flow EMA).
"""
from __future__ import annotations

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import (
    AggTradeOrderFlowExtrasActor,
)
from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
START_NS = 1_773_100_800_000_000_000


def _tick(
    price: float,
    quantity: float,
    *,
    ts_event_ns: int,
    trade_id: str,
    buyer_aggressive: bool = True,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(price)),
        size=Quantity.from_str(str(quantity)),
        aggressor_side=AggressorSide.BUYER if buyer_aggressive else AggressorSide.SELLER,
        trade_id=TradeId(trade_id),
        ts_event=ts_event_ns,
        ts_init=ts_event_ns,
    )


def _register(actor):
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("NATIVE-CLOSE-GUARD-001"), clock=clock)
    actor.register_base(
        portfolio=TestComponentStubs.portfolio(),
        msgbus=msgbus,
        cache=TestComponentStubs.cache(),
        clock=clock,
    )


def test_native_close_synthetic_tick_ignored_by_vpin_actor():
    registry = RegistryAdapter()
    actor = AggTradeOrderFlowExtrasActor(registry=registry)
    _register(actor)

    actor.on_trade_tick(_tick(84_000.0, 10.0, ts_event_ns=START_NS, trade_id="1"))
    snapshot_before = actor._calc.get_vpin_snapshot()

    synthetic = _tick(
        99_999.0, 500.0, ts_event_ns=START_NS + 1_000_000, trade_id="NATIVE-CLOSE-9999"
    )
    actor.on_trade_tick(synthetic)

    snapshot_after = actor._calc.get_vpin_snapshot()
    assert snapshot_after == snapshot_before, (
        "synthetic NATIVE-CLOSE tick must not alter VPIN calculator state"
    )


def test_native_close_synthetic_tick_ignored_by_delta_actor():
    registry = RegistryAdapter()
    actor = DeltaActor(registry=registry)
    _register(actor)

    actor.on_trade_tick(_tick(84_000.0, 10.0, ts_event_ns=START_NS, trade_id="1"))
    before = actor._delta_calc.get_current("5m")

    synthetic = _tick(
        99_999.0, 500.0, ts_event_ns=START_NS + 1_000_000, trade_id="NATIVE-CLOSE-9999"
    )
    actor.on_trade_tick(synthetic)

    after = actor._delta_calc.get_current("5m")
    assert after == before, (
        "synthetic NATIVE-CLOSE tick must not alter DeltaCalculator state"
    )


def test_native_close_synthetic_tick_ignored_by_cvd_actor():
    registry = RegistryAdapter()
    actor = CVDActor(registry=registry)
    _register(actor)

    actor.on_trade_tick(_tick(84_000.0, 10.0, ts_event_ns=START_NS, trade_id="1"))
    before = dict(actor._cvd_calc._cvd)

    synthetic = _tick(
        99_999.0, 500.0, ts_event_ns=START_NS + 1_000_000, trade_id="NATIVE-CLOSE-9999"
    )
    actor.on_trade_tick(synthetic)

    after = dict(actor._cvd_calc._cvd)
    assert after == before, (
        "synthetic NATIVE-CLOSE tick must not alter CVDCalculator state"
    )
