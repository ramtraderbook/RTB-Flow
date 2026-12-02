"""Live subscription must stay on the local custom-data bus."""
from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.identifiers import InstrumentId, TraderId
from nautilus_trader.model.data import DataType

from backend_nautilus.indicators.orderflow.delta import TIMEFRAMES
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor, DeltaSnapshot
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.flow_ema_actor import FlowEmaActor
from backend_nautilus.registry.adapter import RegistryAdapter


def test_start_sends_no_venue_data_commands():
    clock = TestClock()
    bus = MessageBus(trader_id=TraderId("FLOW-LIVE-001"), clock=clock)
    commands = []
    bus.register("DataEngine.execute", commands.append)
    actor = FlowEmaActor(RegistryAdapter(), InstrumentId.from_str("BTCUSDT-PERP.BINANCE"))
    actor.register_base(portfolio=TestComponentStubs.portfolio(), msgbus=bus,
                        cache=TestComponentStubs.cache(), clock=clock)
    actor.start()
    assert commands == []


def test_delta_actor_publish_reaches_every_timeframe():
    clock = TestClock()
    bus = MessageBus(trader_id=TraderId("FLOW-LIVE-002"), clock=clock)
    registry = RegistryAdapter()
    instrument = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    portfolio, cache = TestComponentStubs.portfolio(), TestComponentStubs.cache()
    actor = FlowEmaActor(registry, instrument)
    delta = DeltaActor(registry=registry, data_dir="C:/nonexistent")
    for component in (actor, delta):
        component.register_base(portfolio=portfolio, msgbus=bus, cache=cache, clock=clock)
    actor.start()
    for tf in TIMEFRAMES:
        data_type = DataType(DeltaSnapshot, metadata={"tf": tf})
        for value in (1.0, -1.0):
            snapshot = DeltaSnapshot(str(instrument), tf, 1, 1, {f"delta_{tf}": value})
            delta.publish_data(data_type, snapshot)
        alpha = 2.0 / (delta_period(tf) + 1)
        assert registry.get(f"flow_ema_{tf}") == alpha * -1.0 + (1 - alpha)


def delta_period(tf):
    from backend_nautilus.indicators.orderflow.delta import DELTA_ACCUM_BARS_BY_TF
    return DELTA_ACCUM_BARS_BY_TF[tf]
