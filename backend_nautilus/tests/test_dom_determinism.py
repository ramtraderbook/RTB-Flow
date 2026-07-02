"""DOM determinism test — PR3 Task 6.2.

Covers spec "Depth Determinism"; design D5. Runs the actor pipeline over the
same fixed real parquet window (`backend_nautilus/tests/fixtures/data/
btcusdt/depth_snapshots/2026-03-19.parquet`) twice and asserts the full
sequence of published DOM snapshots is bit-identical across runs — including
the `None` values for the 3 unrecoverable keys. Bit-identical determinism is
the fidelity contract: same code + same data + no wall-clock => same output,
every time (backtester must be reproducible, per CLAUDE.md "El backtester
debe ser DETERMINÍSTICO").
"""
from __future__ import annotations

import pandas as pd

from backend_nautilus.data.catalog_helpers import bucketed_depth_from_df, make_instrument
from backend_nautilus.indicators.depth.depth_actor import DepthSnapshotActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

import pytest

REQUIRED_DATA_FILES = ("btcusdt/depth_snapshots/2026-03-19.parquet",)
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = None
    _DATA_AVAILABLE = False

_ALL_KEYS = (
    "dom_levels",
    "dom_bid_total",
    "dom_ask_total",
    "dom_ratio",
    "dom_imbalance_pct",
    "dom_pressure",
    "dom_mid_price",
    "dom_best_ask",
    "dom_best_bid",
    "dom_spread",
    "dom_spread_ticks",
)


def _load_real_window(n_rows: int = 300) -> pd.DataFrame:
    path = DATA_DIR / "btcusdt" / "depth_snapshots" / "2026-03-19.parquet"
    df = pd.read_parquet(path)
    return df.sort_values("timestamp").reset_index(drop=True).iloc[:n_rows]


def _run_pipeline_and_capture_sequence(df: pd.DataFrame) -> list[dict]:
    """Feed every row through a fresh actor; snapshot the registry after each on_data()."""
    instrument = make_instrument()
    registry = RegistryAdapter()
    actor = DepthSnapshotActor(registry=registry)

    sequence: list[dict] = []
    for row in df.itertuples(index=False):
        snapshot = bucketed_depth_from_df(row, instrument)
        actor.on_data(snapshot)
        sequence.append({key: registry.get(key) for key in _ALL_KEYS})
    return sequence


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
def test_dom_snapshot_sequence_is_bit_identical_across_two_runs():
    df = _load_real_window()

    run_1 = _run_pipeline_and_capture_sequence(df)
    run_2 = _run_pipeline_and_capture_sequence(df)

    assert len(run_1) == len(run_2)
    assert len(run_1) > 0, "no rows processed from the real fixture window"

    for i, (snap_1, snap_2) in enumerate(zip(run_1, run_2)):
        assert snap_1 == snap_2, f"snapshot #{i} diverged between run 1 and run 2: {snap_1} != {snap_2}"

    # Explicitly confirm the 3 unrecoverable keys stayed None (not fabricated
    # differently) across both runs, in every snapshot.
    for i, snap in enumerate(run_1):
        for key in ("dom_best_bid", "dom_spread", "dom_spread_ticks"):
            assert snap[key] is None, f"snapshot #{i} {key} should be None"


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
def test_dom_sequence_captures_a_row_per_processed_snapshot():
    """Sanity check that the captured sequence spans the full window (not a
    trivially short/degenerate comparison), even though throttled rows repeat
    the prior registry state instead of publishing a fresh value."""
    df = _load_real_window()
    run_1 = _run_pipeline_and_capture_sequence(df)

    assert len(run_1) == len(df)
    assert len(run_1) > 1
