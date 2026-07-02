"""Actor-level tests for TradeVelocityActor: registry publication + the
NATIVE-CLOSE-* synthetic-tick guard (parity with FootprintActor/ImbalanceActor)."""
from __future__ import annotations

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.trade_velocity import BUCKET_NS, ROLLING_WINDOW
from backend_nautilus.indicators.orderflow.trade_velocity_actor import TradeVelocityActor
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
START_NS = 1_773_100_800_000_000_000


def _make_actor() -> tuple[TradeVelocityActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("TRADE-VELOCITY-001"), clock=clock)
    registry = RegistryAdapter()
    actor = TradeVelocityActor(registry=registry)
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


def test_registry_keys_absent_until_first_bucket_closes():
    actor, registry = _make_actor()

    assert registry.get("trade_velocity_rate") is None
    assert registry.get("trade_velocity_z") is None
    assert registry.get("trade_velocity_bucket_count") is None

    actor.on_trade_tick(_tick(95_000.0, 0.5, ts_event_ns=START_NS, trade_id="1"))
    # Still inside bucket 0 — no closure yet.
    assert registry.get("trade_velocity_bucket_count") is None

    actor.on_trade_tick(_tick(95_010.0, 0.5, ts_event_ns=START_NS + BUCKET_NS, trade_id="2"))
    # Bucket 0 just closed.
    assert registry.get("trade_velocity_bucket_count") == 1
    assert registry.get("trade_velocity_rate") == 1 / 10.0
    assert registry.get("trade_velocity_z") is None  # warmup


def test_z_flips_to_float_after_rolling_window_buckets():
    actor, registry = _make_actor()

    for i in range(ROLLING_WINDOW + 1):
        actor.on_trade_tick(
            _tick(95_000.0, 0.1, ts_event_ns=START_NS + i * BUCKET_NS, trade_id=f"t{i}")
        )

    assert registry.get("trade_velocity_bucket_count") == ROLLING_WINDOW
    assert isinstance(registry.get("trade_velocity_z"), float)


def test_native_close_synthetic_tick_ignored():
    """NATIVE-CLOSE-* synthetic ticks are execution plumbing (reduce-only
    bracket exit fills), not market activity — must not affect bucket state."""
    actor, registry = _make_actor()

    actor.on_trade_tick(_tick(95_000.0, 0.5, ts_event_ns=START_NS, trade_id="1"))
    actor.on_trade_tick(
        _tick(95_010.0, 0.5, ts_event_ns=START_NS + BUCKET_NS, trade_id="2")
    )
    count_before = registry.get("trade_velocity_bucket_count")

    synthetic = _tick(
        99_999.0, 500.0,
        ts_event_ns=START_NS + BUCKET_NS + 1_000_000,
        trade_id="NATIVE-CLOSE-9999",
    )
    actor.on_trade_tick(synthetic)

    assert registry.get("trade_velocity_bucket_count") == count_before, (
        "synthetic NATIVE-CLOSE tick must not alter bucket state"
    )
