"""Runtime wall-clock gate for the 4 depth actors — PR5 task 5.4 (E1-E4 review, E3).

`test_no_wall_clock_backtest_paths.py` already covers:
- A static AST scan over `backend_nautilus/indicators/` (includes the depth
  actors by directory rglob) plus an explicit file-level scan of
  `depth_actor.py`/`depth_data.py`.
- A RUNTIME monkeypatch gate (`test_wall_clock_monkeypatch_bounded_replay`)
  that drives a full replay loop fed from `aggTrades` — but that replay
  wires up the trade-stream actors (general/orderflow/technical), NOT the
  depth actors, because the depth actors consume `BucketedDepthSnapshot`
  from `depth_snapshots` parquet, a separate data source never touched by
  that replay loop.

This file closes that gap: it drives each of the 4 depth actors
(`DepthSnapshotActor`, `WallActor`, `StackingActor`, `ExhaustionActor`)
directly via `on_data()` with REAL fixture snapshots, while `time.time`,
`time.monotonic`, and `datetime.now` are monkeypatched to raise. A pass
means none of the 4 actors touch wall-clock on the depth `on_data` hot
path — mirroring the fidelity CORE rule (all sim-time from
`data.ts_event`, never wall-clock) with an executable check, not just a
static scan.
"""
from __future__ import annotations

import datetime as _dt
import time

import pandas as pd
import pytest

from backend_nautilus.data.catalog_helpers import bucketed_depth_from_df, make_instrument
from backend_nautilus.indicators.depth.depth_actor import DepthSnapshotActor
from backend_nautilus.indicators.depth.exhaustion_actor import ExhaustionActor
from backend_nautilus.indicators.depth.stacking_actor import StackingActor
from backend_nautilus.indicators.depth.wall_actor import WallActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

REQUIRED_DATA_FILES = ("btcusdt/depth_snapshots/2026-03-19.parquet",)
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = None
    _DATA_AVAILABLE = False


def _load_real_window(n_rows: int = 50) -> pd.DataFrame:
    path = DATA_DIR / "btcusdt" / "depth_snapshots" / "2026-03-19.parquet"
    df = pd.read_parquet(path)
    return df.sort_values("timestamp").reset_index(drop=True).iloc[:n_rows]


class TimeLeakError(AssertionError):
    """Raised when a depth actor's on_data() path touches wall-clock time."""


def _raise_time_leak(*_args, **_kwargs):
    raise TimeLeakError("wall-clock access in depth actor on_data() path")


class _NoNowDateTime(_dt.datetime):
    @classmethod
    def now(cls, *_args, **_kwargs):
        raise TimeLeakError("datetime.now() access in depth actor on_data() path")


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
class TestDepthActorsRuntimeWallClockGate:
    """Drive each actor's on_data() with wall-clock APIs raising on touch."""

    @pytest.mark.parametrize(
        "actor_cls",
        [DepthSnapshotActor, WallActor, StackingActor, ExhaustionActor],
        ids=["depth_actor", "wall_actor", "stacking_actor", "exhaustion_actor"],
    )
    def test_actor_on_data_never_touches_wall_clock(self, actor_cls, monkeypatch):
        df = _load_real_window(n_rows=50)
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = actor_cls(registry=registry)

        monkeypatch.setattr(time, "time", _raise_time_leak)
        monkeypatch.setattr(time, "monotonic", _raise_time_leak)
        monkeypatch.setattr(_dt, "datetime", _NoNowDateTime)

        processed = 0
        for row in df.itertuples(index=False):
            snapshot = bucketed_depth_from_df(row, instrument)
            actor.on_data(snapshot)
            processed += 1

        assert processed == len(df), "not all fixture rows were fed through on_data()"
