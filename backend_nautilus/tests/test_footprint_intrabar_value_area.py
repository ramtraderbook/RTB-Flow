from __future__ import annotations

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator
from backend_nautilus.indicators.orderflow.footprint_actor import (
    FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS,
    FootprintActor,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _make_actor() -> tuple[FootprintActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("FOOTPRINT-VA-001"), clock=clock)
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


def _seed_bins(actor: FootprintActor, n: int, *, start_ms: int = 1_000) -> None:
    for idx in range(n):
        actor.on_trade_tick(
            _tick(84_000.0 + idx * 10.0, 1.0 + idx, ts_ms=start_ms + idx * 1_000)
        )


def test_live_value_area_publishes_before_bar_close() -> None:
    actor, registry = _make_actor()

    _seed_bins(actor, 5)

    vah = registry.get("footprint_vah_live_5m")
    val = registry.get("footprint_val_live_5m")
    assert vah is not None and vah > 0.0
    assert val is not None and val > 0.0
    assert vah >= val
    assert isinstance(registry.get("footprint_single_prints_live_5m"), list)
    assert isinstance(registry.get("footprint_high_vol_nodes_live_5m"), list)
    assert isinstance(registry.get("footprint_low_vol_nodes_live_5m"), list)
    # Closed key must not be created by the intrabar path.
    assert registry.get("footprint_vah_5m") is None


def test_live_value_area_warmup_guard_under_five_bins() -> None:
    actor, registry = _make_actor()

    _seed_bins(actor, 3)

    assert registry.get("footprint_vah_live_5m") == 0.0
    assert registry.get("footprint_val_live_5m") == 0.0
    assert registry.get("footprint_single_prints_live_5m") == []
    assert registry.get("footprint_high_vol_nodes_live_5m") == []
    assert registry.get("footprint_low_vol_nodes_live_5m") == []


def test_live_value_area_all_timeframes_present() -> None:
    actor, registry = _make_actor()

    _seed_bins(actor, 5)

    for tf in ("5m", "15m", "1h", "4h", "1D"):
        assert registry.get(f"footprint_vah_live_{tf}") is not None
        assert registry.get(f"footprint_val_live_{tf}") is not None


def test_live_value_area_throttled_by_sim_time() -> None:
    actor, registry = _make_actor()
    _seed_bins(actor, 5, start_ms=1_000)
    baseline_vah = registry.get("footprint_vah_live_5m")
    assert baseline_vah > 0.0

    # Within throttle window: extend VA upward but suppressed.
    actor.on_trade_tick(_tick(84_500.0, 50.0, ts_ms=5_500))
    assert registry.get("footprint_vah_live_5m") == baseline_vah

    # At throttle boundary: publishes updated VA.
    actor.on_trade_tick(
        _tick(84_500.0, 50.0, ts_ms=5_000 + FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS)
    )
    assert registry.get("footprint_vah_live_5m") >= baseline_vah


def test_intrabar_value_area_equals_close_value() -> None:
    """Fidelity: intrabar VAH/VAL must equal the close value for identical state."""
    trades = [
        {"price": 84_000.0 + i * 10.0, "qty": 1.0 + (i % 4), "buy": i % 2 == 0}
        for i in range(8)
    ]

    # Path A: read value area intrabar (no close).
    calc_live = FootprintCalculator()
    for tf in ("5m", "15m", "1h", "4h", "1D"):
        calc_live.open_period(tf, 0.0)
    for i, t in enumerate(trades):
        calc_live.add_trade(
            {
                "timestamp": (i + 1) * 1_000,
                "price": t["price"],
                "quantity": t["qty"],
                "is_buyer_maker": not t["buy"],
            }
        )
    live = calc_live.get_current_value_area("5m")

    # Path B: same trades, then close and read the closed indicators.
    calc_close = FootprintCalculator()
    for tf in ("5m", "15m", "1h", "4h", "1D"):
        calc_close.open_period(tf, 0.0)
    for i, t in enumerate(trades):
        calc_close.add_trade(
            {
                "timestamp": (i + 1) * 1_000,
                "price": t["price"],
                "quantity": t["qty"],
                "is_buyer_maker": not t["buy"],
            }
        )
    calc_close.close_period("5m", 0.0)
    closed = calc_close.get_all_indicators("5m")

    assert live["footprint_vah_live_5m"] == closed["footprint_vah_5m"]
    assert live["footprint_val_live_5m"] == closed["footprint_val_5m"]
    assert live["footprint_single_prints_live_5m"] == closed["footprint_single_prints_5m"]
    assert live["footprint_high_vol_nodes_live_5m"] == closed["footprint_high_vol_nodes_5m"]
    assert live["footprint_low_vol_nodes_live_5m"] == closed["footprint_low_vol_nodes_5m"]
