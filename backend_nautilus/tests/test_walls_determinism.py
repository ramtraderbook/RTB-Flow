"""Walls determinism test — T1.3 (mirrors `test_dom_determinism.py` shape).

Runs the WallActor pipeline over the same fixed real parquet window twice and
asserts the full sequence of published wall snapshots is bit-identical across
runs. Same fidelity contract as DOM: same code + same data + no wall-clock =>
same output, every time (CLAUDE.md "El backtester debe ser DETERMINÍSTICO").
"""
from __future__ import annotations

import pandas as pd
import pytest

from backend_nautilus.data.catalog_helpers import bucketed_depth_from_df, make_instrument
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

_ALL_KEYS = (
    "bid_walls", "ask_walls", "bid_wall_count", "ask_wall_count",
    "bid_wall_near_price", "ask_wall_near_price", "nearest_bid_wall",
    "nearest_ask_wall", "wall_dominant", "thick_wall_bid", "thick_wall_ask",
    "wall_total_bid_qty", "wall_total_ask_qty",
)


def _load_real_window(n_rows: int = 300) -> pd.DataFrame:
    path = DATA_DIR / "btcusdt" / "depth_snapshots" / "2026-03-19.parquet"
    df = pd.read_parquet(path)
    return df.sort_values("timestamp").reset_index(drop=True).iloc[:n_rows]


def _run_pipeline_and_capture_sequence(df: pd.DataFrame) -> list[dict]:
    instrument = make_instrument()
    registry = RegistryAdapter()
    actor = WallActor(registry=registry)

    sequence: list[dict] = []
    for row in df.itertuples(index=False):
        snapshot = bucketed_depth_from_df(row, instrument)
        actor.on_data(snapshot)
        sequence.append({key: registry.get(key) for key in _ALL_KEYS})
    return sequence


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
def test_walls_snapshot_sequence_is_bit_identical_across_two_runs():
    df = _load_real_window()

    run_1 = _run_pipeline_and_capture_sequence(df)
    run_2 = _run_pipeline_and_capture_sequence(df)

    assert len(run_1) == len(run_2)
    assert len(run_1) > 0, "no rows processed from the real fixture window"

    for i, (snap_1, snap_2) in enumerate(zip(run_1, run_2)):
        assert snap_1 == snap_2, f"snapshot #{i} diverged between run 1 and run 2: {snap_1} != {snap_2}"


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
def test_walls_sequence_captures_a_row_per_processed_snapshot():
    """Sanity check that the captured sequence spans the full window (not a
    trivially short/degenerate comparison), even though throttled rows repeat
    the prior registry state instead of publishing a fresh value."""
    df = _load_real_window()
    run_1 = _run_pipeline_and_capture_sequence(df)

    assert len(run_1) == len(df)
    assert len(run_1) > 1
