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

_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")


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


def _feed_calc(calc: FootprintCalculator, trades: list[dict]) -> None:
    for tf in _ALL_TFS:
        calc.open_period(tf, 0.0)
    for i, t in enumerate(trades):
        calc.add_trade(
            {
                "timestamp": (i + 1) * 1_000,
                "price": t["price"],
                "quantity": t["qty"],
                "is_buyer_maker": not t["buy"],
            }
        )


# Trades with a genuine price gap (single print) and one dominant-volume level
# (high-vol node) so that single_prints / high_vol_nodes / low_vol_nodes are all
# non-empty — otherwise their parity assertions would hold vacuously.
_RICH_TRADES = [
    {"price": 84_000.0, "qty": 1.0, "buy": True},
    {"price": 84_010.0, "qty": 1.0, "buy": False},
    {"price": 84_020.0, "qty": 40.0, "buy": True},   # dominant → high-vol node
    {"price": 84_030.0, "qty": 1.0, "buy": True},
    {"price": 84_040.0, "qty": 1.0, "buy": False},
    {"price": 84_200.0, "qty": 1.0, "buy": True},    # gap ≫ tick → single print
]


def test_live_value_area_publishes_before_bar_close() -> None:
    actor, registry = _make_actor()

    _seed_bins(actor, 5)

    vpoc = registry.get("footprint_vpoc_live_5m")
    vah = registry.get("footprint_vah_live_5m")
    val = registry.get("footprint_val_live_5m")
    assert vah is not None and vah > 0.0
    assert val is not None and val > 0.0
    # Value area is expanded from the VPOC, so the invariant must hold on the
    # published live keys (the MAJOR that a separate VPOC computation broke).
    assert val <= vpoc <= vah
    assert isinstance(registry.get("footprint_single_prints_live_5m"), list)
    assert isinstance(registry.get("footprint_high_vol_nodes_live_5m"), list)
    assert isinstance(registry.get("footprint_low_vol_nodes_live_5m"), list)
    # Closed keys must not be created by the intrabar path.
    assert registry.get("footprint_vah_5m") is None
    assert registry.get("footprint_vpoc_5m") is None


def test_live_value_area_warmup_guard_under_five_bins() -> None:
    actor, registry = _make_actor()

    _seed_bins(actor, 3)

    assert registry.get("footprint_vpoc_live_5m") == 0.0
    assert registry.get("footprint_poc_delta_live_5m") == 0.0
    assert registry.get("footprint_vah_live_5m") == 0.0
    assert registry.get("footprint_val_live_5m") == 0.0
    assert registry.get("footprint_single_prints_live_5m") == []
    assert registry.get("footprint_high_vol_nodes_live_5m") == []
    assert registry.get("footprint_low_vol_nodes_live_5m") == []


def test_live_value_area_guard_at_four_bins_boundary() -> None:
    # Guard is `< 5`, so exactly 4 distinct price bins must still be neutral.
    actor, registry = _make_actor()

    _seed_bins(actor, 4)

    assert registry.get("footprint_vah_live_5m") == 0.0
    assert registry.get("footprint_val_live_5m") == 0.0


def test_live_value_area_all_timeframes_present() -> None:
    actor, registry = _make_actor()

    _seed_bins(actor, 5)

    for tf in _ALL_TFS:
        assert registry.get(f"footprint_vah_live_{tf}") is not None
        assert registry.get(f"footprint_val_live_{tf}") is not None
        assert registry.get(f"footprint_vpoc_live_{tf}") is not None


def test_live_value_area_throttled_by_sim_time() -> None:
    actor, registry = _make_actor()
    _seed_bins(actor, 5, start_ms=1_000)
    baseline_vah = registry.get("footprint_vah_live_5m")
    assert baseline_vah <= 84_040.0

    # Within throttle window: add a dominant level at 84_500 but stay suppressed.
    actor.on_trade_tick(_tick(84_500.0, 50.0, ts_ms=5_500))
    assert registry.get("footprint_vah_live_5m") == baseline_vah

    # At throttle boundary: publishes. The 84_500 level (100 BTC total) now
    # dominates, collapsing the value area onto it — strict equality proves the
    # boundary publish actually happened (a suppressed publish would keep baseline).
    actor.on_trade_tick(
        _tick(84_500.0, 50.0, ts_ms=5_000 + FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS)
    )
    assert registry.get("footprint_vah_live_5m") == 84_500.0
    assert registry.get("footprint_vpoc_live_5m") == 84_500.0


def test_intrabar_scalars_equal_close_value() -> None:
    """Fidelity: intrabar scalars must equal the close value for identical state.

    Uses trades that produce non-empty single_prints / high_vol_nodes /
    low_vol_nodes so every parity assertion is meaningful (not vacuously equal).
    """
    # Path A: read scalars intrabar (no close).
    calc_live = FootprintCalculator()
    _feed_calc(calc_live, _RICH_TRADES)
    live = calc_live.get_live_scalars("5m")

    # Path B: same trades, then close and read the closed indicators.
    calc_close = FootprintCalculator()
    _feed_calc(calc_close, _RICH_TRADES)
    calc_close.close_period("5m", 0.0)
    closed = calc_close.get_all_indicators("5m")

    # Sanity: the fixture actually exercises all three node families.
    assert live["footprint_single_prints_live_5m"], "fixture must produce a single print"
    assert live["footprint_high_vol_nodes_live_5m"], "fixture must produce a high-vol node"
    assert live["footprint_low_vol_nodes_live_5m"], "fixture must produce a low-vol node"

    assert live["footprint_vpoc_live_5m"] == closed["footprint_vpoc_5m"]
    assert live["footprint_poc_delta_live_5m"] == closed["footprint_poc_delta_5m"]
    assert live["footprint_vah_live_5m"] == closed["footprint_vah_5m"]
    assert live["footprint_val_live_5m"] == closed["footprint_val_5m"]
    assert live["footprint_single_prints_live_5m"] == closed["footprint_single_prints_5m"]
    assert live["footprint_high_vol_nodes_live_5m"] == closed["footprint_high_vol_nodes_5m"]
    assert live["footprint_low_vol_nodes_live_5m"] == closed["footprint_low_vol_nodes_5m"]


def test_live_vpoc_within_value_area_on_volume_tie() -> None:
    """On a total-volume tie, VPOC must stay inside [val, vah].

    Two price bins share the max volume; VPOC and the value area come from the
    same _build_profile, so the invariant holds regardless of tie-break order.
    """
    # Five bins, two of them (84_010 and 84_030) tie for the max volume.
    tie_trades = [
        {"price": 84_000.0, "qty": 1.0, "buy": True},
        {"price": 84_010.0, "qty": 5.0, "buy": True},
        {"price": 84_020.0, "qty": 1.0, "buy": False},
        {"price": 84_030.0, "qty": 5.0, "buy": False},
        {"price": 84_040.0, "qty": 1.0, "buy": True},
    ]
    calc = FootprintCalculator()
    _feed_calc(calc, tie_trades)
    live = calc.get_live_scalars("5m")

    vpoc = live["footprint_vpoc_live_5m"]
    vah = live["footprint_vah_live_5m"]
    val = live["footprint_val_live_5m"]
    assert val <= vpoc <= vah
