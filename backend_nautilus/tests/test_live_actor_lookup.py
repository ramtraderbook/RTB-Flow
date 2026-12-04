"""Live actor discovery uses canonical slots across Python and native hosts."""

from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.live.actor_lookup import find_actor


class DerivedOITracker(OITrackerActor):
    pass


class StubEngine:
    def key_table(self):
        return []


def test_finds_python_oi_and_subclass(tmp_path):
    actor = OITrackerActor(registry=None, data_dir=tmp_path)
    derived = DerivedOITracker(registry=None, data_dir=tmp_path)
    assert find_actor([actor], "oi_tracker") is actor
    assert find_actor([derived], "oi_tracker") is derived


def test_finds_native_oi_slot(tmp_path):
    actor = NativeEngineActor(registry=None, data_dir=tmp_path, slot="oi_tracker", engine=StubEngine())
    assert find_actor([actor], "oi_tracker") is actor
    assert find_actor([actor], "layering") is None
    # Native hosts inherit OHLCVActor regardless of their actual slot.
    assert find_actor([actor], "ohlcv") is None


def test_finds_layering_and_absent():
    actor = LayeringActor(registry=None)
    assert find_actor([actor], "layering") is actor
    assert find_actor([actor], "oi_tracker") is None
    assert find_actor([], "oi_tracker") is None
