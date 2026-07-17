"""Tests for OILookup — parity with replay.py oi_lookup construction.

Note: the map key is now 5m-snapped at build (matching get()'s query snap) —
a no-op on real 5m-aligned OI data (byte-exact) but robust to a hypothetical
non-aligned parquet (see test_non_aligned_timestamp_key_is_snapped). So parity
with the retired legacy raw-key construction holds only for aligned data,
by design.

Phase A gate: ALL tests must pass before Phase B/C/D begin.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pandas as pd
import pytest

from backend_nautilus.data.oi_lookup import OILookup

DATA_DIR = Path(str(Path(__file__).resolve().parents[2] / "data"))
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
        assert lookup.get(snap_ms + 300_000) is None


# ---------------------------------------------------------------------------
# A.2b — FIX 1: map key is snapped at build time (robustness net for
# non-5m-aligned OI timestamps, e.g. API jitter / future format change).
# ---------------------------------------------------------------------------

def test_non_aligned_timestamp_key_is_snapped():
    """A parquet with a NON-5m-aligned OI timestamp must still be findable
    via get() on the snapped period — the map key is snapped at build time,
    not just the query."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        oi_dir = tmp_path / "btcusdt" / "oi_history"
        oi_dir.mkdir(parents=True)
        base_snap_ms = 1_000_000 * 300_000
        jittered_ts = base_snap_ms + 123  # 123ms off the 5m boundary
        df = pd.DataFrame({"timestamp": [jittered_ts], "sum_open_interest": [99.9]})
        df.to_parquet(oi_dir / "jittered.parquet", index=False)

        lookup = OILookup(tmp_path)

        # The map key itself is snapped, not the raw jittered timestamp.
        assert lookup.map == {base_snap_ms: 99.9}
        # get() on the snapped period finds the value.
        assert lookup.get(base_snap_ms) == 99.9


# ---------------------------------------------------------------------------
# A.3 — Miss returns None (not KeyError, not fabricated 0.0)
#
# CONTRACT CHANGE (data-layer audit, FIX A/G1): real BTC perp OI is never
# 0.0. The old `.get(snap_ms, 0.0)` default (byte-exact replica of the
# retired legacy replay.py) fabricated an impossible value on every miss
# (pre-2026-02-13, or any gap), producing false "OI collapsed -100%" /
# pinned-percentile signals downstream. Renamed from test_miss_returns_zero.
# ---------------------------------------------------------------------------

def test_miss_returns_none():
    """get() for unknown timestamp must return None (graceful degradation)."""
    with tempfile.TemporaryDirectory() as tmp:
        lookup = OILookup(Path(tmp))
        result = lookup.get(1_700_000_000_000)
        assert result is None


# ---------------------------------------------------------------------------
# A.4 — Empty dir (no oi_history directory)
# ---------------------------------------------------------------------------

def test_empty_dir_no_crash():
    """Missing oi_history directory must produce empty map, no crash."""
    with tempfile.TemporaryDirectory() as tmp:
        lookup = OILookup(Path(tmp))
        assert lookup.map == {}
        assert lookup.get(1_700_000_000_000) is None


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
        assert lookup.get(1_700_000_000_000) is None


# ---------------------------------------------------------------------------
# A.6 — camelCase column accepted (FIX C/G4)
# ---------------------------------------------------------------------------

def test_camelcase_column_accepted():
    """A parquet using 'sumOpenInterest' (camelCase, declared valid by
    data_loader.py's _AVAILABILITY_SCHEMA_COLUMNS) must be loaded, not
    silently dropped."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        oi_dir = tmp_path / "btcusdt" / "oi_history"
        oi_dir.mkdir(parents=True)
        snap_ms = 1_000_000 * 300_000
        df = pd.DataFrame({"timestamp": [snap_ms], "sumOpenInterest": [77.7]})
        df.to_parquet(oi_dir / "camel.parquet", index=False)

        lookup = OILookup(tmp_path)
        assert lookup.map == {snap_ms: 77.7}
        assert lookup.get(snap_ms) == 77.7


# ---------------------------------------------------------------------------
# A.7 — Per-file read failure logs a warning, does not crash the build
# ---------------------------------------------------------------------------

def test_bad_file_logs_warning_not_crash(caplog):
    """A corrupt/unreadable parquet file must log a WARNING (filename +
    exception) and be skipped — never abort the whole map construction."""
    import logging

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        oi_dir = tmp_path / "btcusdt" / "oi_history"
        oi_dir.mkdir(parents=True)

        # Write a bad "parquet" file (not actually valid parquet content)
        bad_file = oi_dir / "corrupt.parquet"
        bad_file.write_bytes(b"not a parquet file")

        # A good file alongside it must still be loaded
        snap_ms = 2_000_000 * 300_000
        df = pd.DataFrame({"timestamp": [snap_ms], "sum_open_interest": [10.0]})
        df.to_parquet(oi_dir / "good.parquet", index=False)

        with caplog.at_level(logging.WARNING):
            lookup = OILookup(tmp_path)

        assert lookup.map == {snap_ms: 10.0}
        assert any("corrupt.parquet" in rec.message for rec in caplog.records), (
            "Expected a WARNING log mentioning the bad filename, got: "
            f"{[rec.message for rec in caplog.records]}"
        )
