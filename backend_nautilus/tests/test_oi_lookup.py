"""Tests for OILookup — verifies byte-exact parity with replay.py oi_lookup construction.

Phase A gate: ALL tests must pass before Phase B/C/D begin.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pandas as pd
import pytest

from backend_nautilus.data.oi_lookup import OILookup

DATA_DIR = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0/data")
SYMBOL = "btcusdt"


def _build_replay_oi_lookup(data_dir: Path, symbol: str = "btcusdt") -> dict[int, float]:
    """Replicate replay.py:730-739 exactly — used as reference."""
    oi_lookup: dict[int, float] = {}
    oi_dir = os.path.join(str(data_dir), symbol.lower(), "oi_history")
    if os.path.isdir(oi_dir):
        for fname in sorted(os.listdir(oi_dir)):
            if fname.endswith(".parquet"):
                try:
                    df_oi = pd.read_parquet(os.path.join(oi_dir, fname))
                    for row in df_oi.itertuples(index=False):
                        oi_lookup[int(row.timestamp)] = float(row.sum_open_interest)
                except Exception:
                    pass
    return oi_lookup


# ---------------------------------------------------------------------------
# A.1 — Map equals replay construction
# ---------------------------------------------------------------------------

def test_map_equals_replay_construction():
    """OILookup.map must be bit-exact equal to replay.py oi_lookup dict."""
    reference = _build_replay_oi_lookup(DATA_DIR)
    lookup = OILookup(DATA_DIR)
    assert lookup.map == reference, (
        f"Map mismatch: "
        f"len(ref)={len(reference)}, len(got)={len(lookup.map)}"
    )


# ---------------------------------------------------------------------------
# A.2 — 5m snapping (floor not round)
# ---------------------------------------------------------------------------

def test_5m_snapping_floor():
    """get() must floor to 5m boundary, not round."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        oi_dir = tmp_path / "btcusdt" / "oi_history"
        oi_dir.mkdir(parents=True)
        # Put an OI value exactly on a 5m boundary
        snap_ms = 1_000_000 * 300_000  # exactly on a 5m boundary
        df = pd.DataFrame({"timestamp": [snap_ms], "sum_open_interest": [42.5]})
        df.to_parquet(oi_dir / "test.parquet", index=False)

        lookup = OILookup(tmp_path)

        # Querying exactly on boundary
        assert lookup.get(snap_ms) == 42.5

        # Querying 1ms before next boundary (still in same 5m bucket)
        assert lookup.get(snap_ms + 299_999) == 42.5

        # Querying exactly on next boundary (different bucket, miss)
        assert lookup.get(snap_ms + 300_000) == 0.0


# ---------------------------------------------------------------------------
# A.3 — Miss returns 0.0 (not KeyError, not None)
# ---------------------------------------------------------------------------

def test_miss_returns_zero():
    """get() for unknown timestamp must return 0.0."""
    with tempfile.TemporaryDirectory() as tmp:
        lookup = OILookup(Path(tmp))
        result = lookup.get(1_700_000_000_000)
        assert result == 0.0
        assert isinstance(result, float)


# ---------------------------------------------------------------------------
# A.4 — Empty dir (no oi_history directory)
# ---------------------------------------------------------------------------

def test_empty_dir_no_crash():
    """Missing oi_history directory must produce empty map, no crash."""
    with tempfile.TemporaryDirectory() as tmp:
        lookup = OILookup(Path(tmp))
        assert lookup.map == {}
        assert lookup.get(1_700_000_000_000) == 0.0


# ---------------------------------------------------------------------------
# A.5 — Empty parquet (0 rows)
# ---------------------------------------------------------------------------

def test_empty_parquet_no_crash():
    """Parquet with 0 rows must not crash and contribute nothing to map."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        oi_dir = tmp_path / "btcusdt" / "oi_history"
        oi_dir.mkdir(parents=True)
        df = pd.DataFrame({"timestamp": pd.Series([], dtype="int64"),
                           "sum_open_interest": pd.Series([], dtype="float64")})
        df.to_parquet(oi_dir / "empty.parquet", index=False)

        lookup = OILookup(tmp_path)
        assert lookup.map == {}
        assert lookup.get(1_700_000_000_000) == 0.0
