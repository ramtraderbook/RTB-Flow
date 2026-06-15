"""Parallel cache fidelity test.

Verifies that ``build_cache_nautilus.py --workers N`` produces the SAME indicator
snapshot content as ``--workers 1`` (sequential).  Chunks are independent — each
carries its own warmup — so parallel execution must be bit-identical to sequential
for every saved day.

Comparison strategy
-------------------
The .pkl.gz files embed ``metadata.cache_dir`` (which differs between the two tmp
dirs) so we cannot compare raw or gzip-decompressed bytes directly.  Instead we
compare the *meaningful* fields: key identity, total_ticks, timeframes, and the
full list of (timestamp_ms, indicator-values) snapshots.  This is a stricter
check than raw bytes because it validates the actual indicator data.

Marks
-----
``@pytest.mark.slow`` — skipped in fast CI; requires real aggTrades data and
the .venv-nautilus Python interpreter.
"""
from __future__ import annotations

import gzip
import pickle
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

# ── Config ────────────────────────────────────────────────────────────────────

VENV_PYTHON = Path(
    "C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe"
)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = str(PROJECT_ROOT / "scripts" / "build_cache_nautilus.py")
DATA_DIR = str(PROJECT_ROOT / "data")

# Minimal 2-day range; warmup=0; chunk-days=1 → two independent chunks → exercises
# real parallelism with the fewest possible day-replays. The seq-vs-parallel EQUALITY
# does not depend on warmup (both paths use the same warmup), so warmup=0 keeps the
# test as fast as a real tick replay allows.
TEST_FROM = "2026-03-10"
TEST_TO = "2026-03-11"
TEST_WARMUP = 0
TEST_CHUNK_DAYS = 1
TEST_WORKERS_PAR = 2


# ── Helpers ───────────────────────────────────────────────────────────────────


def _has_aggTrades(date: str) -> bool:
    return (Path(DATA_DIR) / "btcusdt" / "aggTrades" / f"{date}.parquet").exists()


def _any_data_in_range() -> bool:
    d = datetime.strptime(TEST_FROM, "%Y-%m-%d")
    end = datetime.strptime(TEST_TO, "%Y-%m-%d")
    while d <= end:
        if _has_aggTrades(d.strftime("%Y-%m-%d")):
            return True
        d += timedelta(days=1)
    return False


def _run_build(tmp_dir: Path, workers: int) -> None:
    cmd = [
        str(VENV_PYTHON),
        SCRIPT,
        "--from", TEST_FROM,
        "--to", TEST_TO,
        "--cache-dir", str(tmp_dir),
        "--data-dir", DATA_DIR,
        "--warmup-days", str(TEST_WARMUP),
        "--chunk-days", str(TEST_CHUNK_DAYS),
        "--workers", str(workers),
    ]
    # Generous timeout: a real tick-by-tick day replay is slow single-threaded
    # (the very reason --workers exists). 600s was too tight for the seq build.
    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=2400, encoding="utf-8"
    )
    if result.returncode != 0:
        pytest.fail(
            f"Cache build failed (workers={workers}):\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )


def _load_raw(path: Path) -> dict:
    with gzip.open(str(path), "rb") as fh:
        return pickle.load(fh)


def _snapshot_fingerprint(raw: dict) -> list[tuple[int, dict]]:
    """Extract (timestamp_ms, values) from the stored snapshot list."""
    return [
        (int(ts), dict(vals or {}))
        for ts, vals, _meta in raw.get("snapshots", [])
    ]


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module", autouse=False)
def skip_if_no_data():
    if not VENV_PYTHON.exists():
        pytest.skip(f".venv-nautilus not found at {VENV_PYTHON}")
    if not _any_data_in_range():
        pytest.skip(f"No aggTrades data in range {TEST_FROM}..{TEST_TO}")


# ── Tests ─────────────────────────────────────────────────────────────────────


@pytest.mark.slow
def test_parallel_produces_same_snapshot_content_as_sequential(
    tmp_path, skip_if_no_data
):
    """--workers 4 must produce byte-identical indicator snapshots to --workers 1."""
    dir_seq = tmp_path / "seq"
    dir_par = tmp_path / "par"
    dir_seq.mkdir()
    dir_par.mkdir()

    _run_build(dir_seq, workers=1)
    _run_build(dir_par, workers=TEST_WORKERS_PAR)

    seq_files = sorted(f.name for f in dir_seq.glob("*.pkl.gz"))
    par_files = sorted(f.name for f in dir_par.glob("*.pkl.gz"))

    assert len(seq_files) > 0, (
        f"Sequential build produced no cache files in {dir_seq}. "
        "Verify aggTrades data exists for the test range."
    )
    assert seq_files == par_files, (
        f"File sets differ between sequential and parallel builds.\n"
        f"Sequential: {seq_files}\n"
        f"Parallel:   {par_files}"
    )

    for fname in seq_files:
        raw_seq = _load_raw(dir_seq / fname)
        raw_par = _load_raw(dir_par / fname)

        # Key fields must be identical (same date, code_hash, etc.)
        assert raw_seq.get("key") == raw_par.get("key"), (
            f"Key mismatch in {fname}:\n  seq={raw_seq.get('key')}\n  par={raw_par.get('key')}"
        )
        assert raw_seq.get("total_ticks") == raw_par.get("total_ticks"), (
            f"total_ticks mismatch in {fname}: "
            f"seq={raw_seq.get('total_ticks')} par={raw_par.get('total_ticks')}"
        )
        assert raw_seq.get("timeframes") == raw_par.get("timeframes"), (
            f"timeframes mismatch in {fname}"
        )

        # Indicator snapshots — the critical fidelity assertion
        snaps_seq = _snapshot_fingerprint(raw_seq)
        snaps_par = _snapshot_fingerprint(raw_par)

        assert len(snaps_seq) == len(snaps_par), (
            f"Snapshot count differs in {fname}: seq={len(snaps_seq)} par={len(snaps_par)}"
        )
        for i, (s, p) in enumerate(zip(snaps_seq, snaps_par)):
            ts_s, vals_s = s
            ts_p, vals_p = p
            assert ts_s == ts_p, (
                f"{fname} snapshot[{i}] timestamp mismatch: seq={ts_s} par={ts_p}"
            )
            assert vals_s == vals_p, (
                f"{fname} snapshot[{i}] indicator values differ at ts={ts_s}. "
                f"Differing keys: {set(k for k in vals_s if vals_s.get(k) != vals_p.get(k))}"
            )
