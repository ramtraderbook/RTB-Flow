"""PR3/C — snapshot isolation against in-place actor mutation.

Before the fix, ``CacheWriter.snapshot()`` (and ``BarSnapshotActor.on_bar``)
captured registry values via a shallow ``dict(_store)``. Mutable container
values (e.g. ``cvd_history_{tf}`` lists appended in-place by an actor) were
shared by reference across every snapshot the writer accumulates for the day,
so a later mutation retroactively corrupted earlier captured snapshots before
serialization. The one-level ``snapshot_copy`` breaks that shared reference.
"""
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
from backend_nautilus.backtest.cache import CacheWriter, snapshot_copy


class _FakeRegistry:
    """Minimal registry exposing the ``_store`` dict CacheWriter reads."""

    def __init__(self) -> None:
        self._store: dict[str, object] = {}


class _FakeBar:
    """Stub bar exposing only what BarSnapshotActor.on_bar reads."""

    def __init__(self, bar_type, ts_event: int) -> None:
        self.bar_type = bar_type
        self.ts_event = ts_event
        self.open = 102.0
        self.low = 100.0
        self.high = 110.0
        self.close = 105.0
        self.volume = 1.0


def test_snapshot_copy_breaks_top_level_list_reference():
    store = {"cvd_history_4h": [1.0, 2.0], "vwap_5m": 95_000.0}
    copied = snapshot_copy(store)

    # Mutating the original list in place must NOT affect the copy.
    store["cvd_history_4h"].append(3.0)
    assert copied["cvd_history_4h"] == [1.0, 2.0]
    # Scalars pass through unchanged.
    assert copied["vwap_5m"] == 95_000.0


def test_snapshot_copy_breaks_top_level_dict_reference():
    store = {"levels": {"vah": 96_000.0}}
    copied = snapshot_copy(store)
    store["levels"]["vah"] = 0.0
    assert copied["levels"] == {"vah": 96_000.0}


def test_cache_writer_snapshots_are_isolated_from_later_mutation():
    registry = _FakeRegistry()
    writer = CacheWriter(registry)

    # First snapshot while the history holds one element.
    registry._store["cvd_history_4h"] = [10.0]
    writer.snapshot(timestamp_ms=1_000)

    # Actor mutates the SAME list object in place, then we snapshot again.
    registry._store["cvd_history_4h"].append(20.0)
    writer.snapshot(timestamp_ms=2_000)

    snaps = writer.snapshots
    assert len(snaps) == 2
    # The first snapshot must still reflect the state at t=1_000, not the
    # later-mutated list. This is the regression that previously failed.
    assert snaps[0].values["cvd_history_4h"] == [10.0]
    assert snaps[1].values["cvd_history_4h"] == [10.0, 20.0]


def test_cache_writer_snapshot_value_is_not_the_registry_object():
    registry = _FakeRegistry()
    registry._store["cvd_history_4h"] = [1.0]
    writer = CacheWriter(registry)
    writer.snapshot(timestamp_ms=1_000)

    captured = writer.snapshots[0].values["cvd_history_4h"]
    # Captured list must be a distinct object from the registry's live list.
    assert captured is not registry._store["cvd_history_4h"]
    assert captured == [1.0]


def test_bar_snapshot_actor_isolates_snapshots_from_later_mutation():
    """Second capture site (BarSnapshotActor.on_bar) must isolate too."""
    registry = _FakeRegistry()
    actor = BarSnapshotActor(
        registry, InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    )

    registry._store["cvd_history_4h"] = [10.0]
    actor.on_bar(_FakeBar(actor._bar_type_5m, ts_event=1_000_000))

    # Actor mutates the same list object in place, then a new bar closes.
    registry._store["cvd_history_4h"].append(20.0)
    actor.on_bar(_FakeBar(actor._bar_type_5m, ts_event=2_000_000))

    snaps = actor.snapshots
    assert len(snaps) == 2
    assert snaps[0]["values"]["cvd_history_4h"] == [10.0]
    assert snaps[1]["values"]["cvd_history_4h"] == [10.0, 20.0]
