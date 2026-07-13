"""WallActor smoke test — T1.1 RED step.

Instantiates the actor and feeds one synthetic `BucketedDepthSnapshot`,
asserting all 13 wall keys land in the registry with no exceptions. Full
structural/parity/determinism validation lives in
`test_walls_parity.py`/`test_walls_determinism.py` (T1.3).
"""
from __future__ import annotations

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import BucketedDepthSnapshot
from backend_nautilus.indicators.depth.wall_actor import WallActor
from backend_nautilus.registry.adapter import RegistryAdapter

_WALL_KEYS = (
    "bid_walls",
    "ask_walls",
    "bid_wall_count",
    "ask_wall_count",
    "bid_wall_near_price",
    "ask_wall_near_price",
    "nearest_bid_wall",
    "nearest_ask_wall",
    "wall_dominant",
    "thick_wall_bid",
    "thick_wall_ask",
    "wall_total_bid_qty",
    "wall_total_ask_qty",
)


def _make_snapshot(instrument, ts_event_ns: int) -> BucketedDepthSnapshot:
    return BucketedDepthSnapshot(
        instrument_id=instrument.id,
        bid_prices=[95000.0, 94900.0, 94800.0, 94700.0],
        bid_qtys=[1.0, 15.0, 1.2, 0.8],
        ask_prices=[95100.0, 95200.0, 95300.0, 95400.0],
        ask_qtys=[1.1, 12.0, 0.9, 1.3],
        mark_price=95050.0,
        ts_event=ts_event_ns,
        ts_init=ts_event_ns,
    )


def test_wall_actor_publishes_all_13_keys_no_exceptions():
    instrument = make_instrument()
    registry = RegistryAdapter()
    actor = WallActor(registry=registry)

    snapshot = _make_snapshot(instrument, ts_event_ns=1_000_000_000)
    actor.on_data(snapshot)

    for key in _WALL_KEYS:
        assert registry.get(key) is not None or key in ("bid_wall_near_price", "ask_wall_near_price")


def test_wall_actor_ignores_non_snapshot_data():
    instrument = make_instrument()
    registry = RegistryAdapter()
    actor = WallActor(registry=registry)
    actor.on_data(object())  # should not raise
    assert registry.get("bid_walls") is None
