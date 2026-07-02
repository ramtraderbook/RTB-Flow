"""Stacking determinism test — T2.4 (mirrors `test_walls_determinism.py`/
`test_dom_determinism.py` shape, STRONGER than PR1's stateless-per-snapshot
test).

Runs the full StackingActor pipeline (actor + `BucketDeltaTracker` +
5-minute window) over the same fixed real parquet window twice and asserts
the full sequence of published stacking snapshots — including the 3 `None`
keys and the window/zone boundaries — is byte-identical between runs. This
exercises the STATEFUL path (accumulated tracker state + sim-time window
eviction), unlike PR1's stateless-per-snapshot walls determinism test. Same
fidelity contract: same code + same data + no wall-clock => same output,
every time (CLAUDE.md "El backtester debe ser DETERMINÍSTICO").
"""
from __future__ import annotations

import pandas as pd
import pytest

from backend_nautilus.data.catalog_helpers import bucketed_depth_from_df, make_instrument
from backend_nautilus.indicators.depth.stacking_actor import StackingActor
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
    "stacking_bid_volume_5m", "stacking_ask_volume_5m",
    "stacking_bid_count_5m", "stacking_ask_count_5m", "stacking_dominant",
    "stacking_significant_last", "stacking_near_price", "stacking_zones",
    "stacking_direction_signal", "sat_on_bid", "sat_on_offer",
    "refreshing_levels", "refreshing_active", "refreshing_side",
)


def _load_real_window(n_rows: int = 300) -> pd.DataFrame:
    path = DATA_DIR / "btcusdt" / "depth_snapshots" / "2026-03-19.parquet"
    df = pd.read_parquet(path)
    return df.sort_values("timestamp").reset_index(drop=True).iloc[:n_rows]


def _run_pipeline_and_capture_sequence(df: pd.DataFrame) -> list[dict]:
    instrument = make_instrument()
    registry = RegistryAdapter()
    actor = StackingActor(registry=registry)

    sequence: list[dict] = []
    for row in df.itertuples(index=False):
        snapshot = bucketed_depth_from_df(row, instrument)
        actor.on_data(snapshot)
        sequence.append({key: registry.get(key) for key in _ALL_KEYS})
    return sequence


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
def test_stacking_snapshot_sequence_is_bit_identical_across_two_runs():
    df = _load_real_window()

    run_1 = _run_pipeline_and_capture_sequence(df)
    run_2 = _run_pipeline_and_capture_sequence(df)

    assert len(run_1) == len(run_2)
    assert len(run_1) > 0, "no rows processed from the real fixture window"

    for i, (snap_1, snap_2) in enumerate(zip(run_1, run_2)):
        assert snap_1 == snap_2, f"snapshot #{i} diverged between run 1 and run 2: {snap_1} != {snap_2}"


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
def test_stacking_sequence_captures_a_row_per_processed_snapshot():
    """Sanity check that the captured sequence spans the full window (not a
    trivially short/degenerate comparison)."""
    df = _load_real_window()
    run_1 = _run_pipeline_and_capture_sequence(df)

    assert len(run_1) == len(df)
    assert len(run_1) > 1


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
def test_stacking_window_state_is_deterministic_across_full_5min_window():
    """Runs a window long enough (>300s) to exercise the time-based eviction
    boundary (StackingActor._events, `popleft()` while stale past
    WINDOW_SECONDS) and asserts the accumulated tracker/window state is
    still bit-identical between two runs — the stateful accumulation is
    exactly what makes this stronger than PR1's stateless determinism
    test."""
    df = _load_real_window(n_rows=400)

    run_1 = _run_pipeline_and_capture_sequence(df)
    run_2 = _run_pipeline_and_capture_sequence(df)

    assert len(run_1) == len(run_2) == len(df)
    for i, (snap_1, snap_2) in enumerate(zip(run_1, run_2)):
        assert snap_1 == snap_2, f"snapshot #{i} diverged between run 1 and run 2: {snap_1} != {snap_2}"
