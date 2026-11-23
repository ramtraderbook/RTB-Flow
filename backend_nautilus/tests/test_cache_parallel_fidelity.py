"""Parallel cache fidelity test.

Verifies that ``build_cache_nautilus.py --workers N`` produces the SAME indicator
snapshot content as ``--workers 1`` (sequential).  Chunks are independent — each
carries its own warmup — so parallel execution must be bit-identical to sequential
for every saved day.

Comparison strategy
-------------------
The .pkl.gz files embed ``metadata.cache_dir`` (which differs between the two tmp
dirs) so we cannot compare raw or gzip-decompressed bytes directly.  Instead we
compare the *meaningful* fields: key identity (``code_hash``/``actor_plan_hash``/
etc.), warmup provenance metadata, total_ticks, timeframes, and the full list of
(timestamp_ms, indicator-values, per-snapshot metadata incl. ``values_post_htf``)
snapshots.  This is a stricter check than raw bytes because it validates the
actual indicator data.

WU7 (cribado-cache-hardening, cache-resilience CR-9):
  - The build subprocess now launches via ``sys.executable`` instead of a
    hardcoded machine-specific interpreter path — this test is portable to any
    host where the invoking Python process itself has ``nautilus_trader``
    importable (e.g. run under ``.venv-nautilus/Scripts/python.exe -m pytest``).
  - The per-snapshot fingerprint now ALSO compares ``values_post_htf`` (the
    JD-R3 FIX A boundary overlay attached to per-snapshot ``metadata``, not
    ``values``) — a parallel-vs-sequential divergence limited to that overlay
    would previously go undetected by the old ``(ts, values)``-only fingerprint.
  - A second scenario (``test_parallel_produces_same_snapshot_content_with_warmup``)
    covers ``warmup_days > 0`` explicitly — the original scenario used
    ``warmup_days=0`` only, which cannot exercise any warmup-provenance
    divergence between the two lanes.

Marks
-----
``@pytest.mark.slow`` — skipped in fast CI; requires real aggTrades data and
a Python interpreter with ``nautilus_trader`` importable (``.venv-nautilus``).
"""
from __future__ import annotations

import gzip
import os
import pickle
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

# ── Config ────────────────────────────────────────────────────────────────────

# WU7: no more hardcoded machine-specific interpreter path — the subprocess is
# launched with THIS process's own interpreter (sys.executable), so the test is
# portable to any host. See CR-9 spec scenario "Test is host-portable (sys-py)".
PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = str(PROJECT_ROOT / "scripts" / "build_cache_nautilus.py")
DATA_DIR = str(PROJECT_ROOT / "data")

try:
    import nautilus_trader  # noqa: F401

    _NAUTILUS_AVAILABLE = True
except ImportError:
    _NAUTILUS_AVAILABLE = False

# Minimal 2-day range; chunk-days=1 → two independent chunks → exercises real
# parallelism with the fewest possible day-replays.
TEST_FROM = "2026-03-10"
TEST_TO = "2026-03-11"
TEST_CHUNK_DAYS = 1
TEST_WORKERS_PAR = 2

# The seq-vs-parallel EQUALITY does not depend on warmup (both lanes use the
# same warmup) — warmup=0 keeps the base scenario as fast as a real tick
# replay allows.
TEST_WARMUP = 0

# WU7 (CR-9): a second, explicit warmup>0 scenario — proves seq-vs-parallel
# parity also holds for the warmup-provenance metadata (warmup_days,
# chunk_start_day) and the values these produce, not just the warmup=0 case.
TEST_WARMUP_NONZERO = 1

# F1 (cribado-r2-sibling-paths, WU10): PRODUCTION geometry — the actual
# defaults scripts/build_cache_nautilus.py / build_cache_range_driver.py ship
# with (ADR-0012: warmup_days=60, chunk_days=30 — see CLAUDE.md "Constantes
# Clave"). The two smaller scenarios above use warmup_days<=1 and chunk_days=1,
# which cannot exercise a bug specific to the LARGER warmup window/chunk size
# actually used in production (e.g. a warmup-window boundary miscount that
# only manifests once the injected warmup prefix is dozens of days long).
TEST_PRODUCTION_WARMUP_DAYS = 60
TEST_PRODUCTION_CHUNK_DAYS = 30

# DayCache-level metadata keys asserted equal between the two lanes (WU7,
# CR-9: "cache metadata (code_hash, actor_plan_hash, warmup)"). code_hash/
# actor_plan_hash live on ``raw["key"]`` (already compared as a whole dict);
# these are the warmup-provenance keys living on ``raw["metadata"]``.
_WARMUP_METADATA_KEYS = (
    "warmup_days",
    "warmup_days_achieved",
    "warmup_days_requested",
    "warmup_degraded",
    "chunk_start_day",
)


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


def _run_build(
    tmp_dir: Path,
    workers: int,
    *,
    warmup_days: int = TEST_WARMUP,
    chunk_days: int = TEST_CHUNK_DAYS,
) -> None:
    cmd = [
        sys.executable,
        SCRIPT,
        "--from", TEST_FROM,
        "--to", TEST_TO,
        "--cache-dir", str(tmp_dir),
        "--data-dir", DATA_DIR,
        "--warmup-days", str(warmup_days),
        "--chunk-days", str(chunk_days),
        "--workers", str(workers),
    ]
    # Generous timeout: a real tick-by-tick day replay is slow single-threaded
    # (the very reason --workers exists). 600s was too tight for the seq build.
    # Measured 2026-11-23 on the production host: ~21.5 min per replayed day, so the
    # warmup case (2 days x 1 warmup day per 1-day chunk = 4 day-replays) needs more
    # than 2400 s. Override with RTB_CACHE_FIDELITY_BUILD_TIMEOUT_S on slow hosts.
    timeout_s = float(os.environ.get("RTB_CACHE_FIDELITY_BUILD_TIMEOUT_S", "2400"))
    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout_s, encoding="utf-8"
    )
    if result.returncode != 0:
        pytest.fail(
            f"Cache build failed (workers={workers}, warmup_days={warmup_days}):\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )


def _load_raw(path: Path) -> dict:
    with gzip.open(str(path), "rb") as fh:
        return pickle.load(fh)


def _snapshot_fingerprint(raw: dict) -> list[tuple[int, dict, dict]]:
    """Extract (timestamp_ms, values, per-snapshot metadata) from the stored
    snapshot list.

    WU7 (cribado-cache-hardening, CR-9): extended from a bare ``(ts, values)``
    pair to also carry the per-snapshot ``metadata`` dict, whose
    ``values_post_htf`` key (JD-R3 FIX A boundary overlay, see
    ``bar_snapshot_actor.py``) is populated by a SEPARATE code path from
    ``values`` — a parallel-vs-sequential divergence confined to that overlay
    would previously go undetected.
    """
    return [
        (int(ts), dict(vals or {}), dict(meta or {}))
        for ts, vals, meta in raw.get("snapshots", [])
    ]


def _assert_builds_match(dir_seq: Path, dir_par: Path, *, label: str) -> None:
    """Shared comparison used by both the warmup=0 and warmup>0 scenarios."""
    seq_files = sorted(f.name for f in dir_seq.glob("*.pkl.gz"))
    par_files = sorted(f.name for f in dir_par.glob("*.pkl.gz"))

    assert len(seq_files) > 0, (
        f"[{label}] Sequential build produced no cache files in {dir_seq}. "
        "Verify aggTrades data exists for the test range."
    )
    assert seq_files == par_files, (
        f"[{label}] File sets differ between sequential and parallel builds.\n"
        f"Sequential: {seq_files}\n"
        f"Parallel:   {par_files}"
    )

    for fname in seq_files:
        raw_seq = _load_raw(dir_seq / fname)
        raw_par = _load_raw(dir_par / fname)

        # Key fields must be identical (same date, code_hash, actor_plan_hash,
        # execution_mode, engine_order_hash).
        assert raw_seq.get("key") == raw_par.get("key"), (
            f"[{label}] Key mismatch in {fname}:\n"
            f"  seq={raw_seq.get('key')}\n  par={raw_par.get('key')}"
        )
        assert raw_seq.get("total_ticks") == raw_par.get("total_ticks"), (
            f"[{label}] total_ticks mismatch in {fname}: "
            f"seq={raw_seq.get('total_ticks')} par={raw_par.get('total_ticks')}"
        )
        assert raw_seq.get("timeframes") == raw_par.get("timeframes"), (
            f"[{label}] timeframes mismatch in {fname}"
        )

        # WU7 (CR-9): warmup-provenance metadata must also match — a chunk
        # built in parallel must record the SAME chunk_start_day/warmup_days*
        # as the sequential build of the identical range/config.
        meta_seq = raw_seq.get("metadata") or {}
        meta_par = raw_par.get("metadata") or {}
        for key in _WARMUP_METADATA_KEYS:
            assert meta_seq.get(key) == meta_par.get(key), (
                f"[{label}] metadata[{key!r}] mismatch in {fname}: "
                f"seq={meta_seq.get(key)!r} par={meta_par.get(key)!r}"
            )

        # Indicator snapshots — the critical fidelity assertion
        snaps_seq = _snapshot_fingerprint(raw_seq)
        snaps_par = _snapshot_fingerprint(raw_par)

        assert len(snaps_seq) == len(snaps_par), (
            f"[{label}] Snapshot count differs in {fname}: "
            f"seq={len(snaps_seq)} par={len(snaps_par)}"
        )
        for i, (s, p) in enumerate(zip(snaps_seq, snaps_par)):
            ts_s, vals_s, meta_s = s
            ts_p, vals_p, meta_p = p
            assert ts_s == ts_p, (
                f"[{label}] {fname} snapshot[{i}] timestamp mismatch: ts_s={ts_s} ts_p={ts_p}"
            )
            assert vals_s == vals_p, (
                f"[{label}] {fname} snapshot[{i}] indicator values differ at ts={ts_s}. "
                f"Differing keys: {set(k for k in vals_s if vals_s.get(k) != vals_p.get(k))}"
            )
            post_htf_s = meta_s.get("values_post_htf") or {}
            post_htf_p = meta_p.get("values_post_htf") or {}
            assert post_htf_s == post_htf_p, (
                f"[{label}] {fname} snapshot[{i}] values_post_htf differs at ts={ts_s}. "
                f"seq={post_htf_s} par={post_htf_p}"
            )


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module", autouse=False)
def skip_if_no_data():
    if not _NAUTILUS_AVAILABLE:
        pytest.skip(
            "nautilus_trader not importable in this interpreter — run under "
            ".venv-nautilus (this test launches its build subprocess via "
            "sys.executable, so the invoking interpreter must have it too)."
        )
    if not _any_data_in_range():
        pytest.skip(f"No aggTrades data in range {TEST_FROM}..{TEST_TO}")


# ── Tests ─────────────────────────────────────────────────────────────────────


@pytest.mark.slow
def test_parallel_produces_same_snapshot_content_as_sequential(
    tmp_path, skip_if_no_data
):
    """--workers N must produce byte-identical indicator snapshots to --workers 1
    (warmup_days=0 baseline)."""
    dir_seq = tmp_path / "seq"
    dir_par = tmp_path / "par"
    dir_seq.mkdir()
    dir_par.mkdir()

    _run_build(dir_seq, workers=1, warmup_days=TEST_WARMUP)
    _run_build(dir_par, workers=TEST_WORKERS_PAR, warmup_days=TEST_WARMUP)

    _assert_builds_match(dir_seq, dir_par, label=f"warmup={TEST_WARMUP}")


@pytest.mark.slow
def test_parallel_produces_same_snapshot_content_with_warmup(
    tmp_path, skip_if_no_data
):
    """WU7 (cribado-cache-hardening, CR-9): the seq-vs-parallel scenario MUST
    also be exercised with warmup_days > 0 — each chunk carries its OWN
    warmup replay (chunk_days=1 here means each of the two save-days is its
    own independent chunk with a distinct chunk_start_day), which is exactly
    where a parallel-worker-specific warmup bug (e.g. state leaking across
    worker processes, or a warmup-window off-by-one only visible when the
    window is non-empty) would surface but a warmup=0 run cannot."""
    dir_seq = tmp_path / "seq_warmup"
    dir_par = tmp_path / "par_warmup"
    dir_seq.mkdir()
    dir_par.mkdir()

    _run_build(dir_seq, workers=1, warmup_days=TEST_WARMUP_NONZERO)
    _run_build(dir_par, workers=TEST_WORKERS_PAR, warmup_days=TEST_WARMUP_NONZERO)

    _assert_builds_match(dir_seq, dir_par, label=f"warmup={TEST_WARMUP_NONZERO}")


@pytest.mark.slow
def test_parallel_produces_same_snapshot_content_at_production_geometry(
    tmp_path, skip_if_no_data
):
    """F1 (cribado-r2-sibling-paths, WU10): seq-vs-parallel parity at the
    ACTUAL production defaults (warmup_days=60, chunk_days=30 — ADR-0012).
    The smaller warmup=0/warmup=1 scenarios above cannot exercise a bug
    specific to a much larger warmup-window/chunk-size boundary (e.g. an
    off-by-one only visible once the injected warmup prefix spans dozens of
    days) — this is the geometry the 516-day production build will actually
    run under."""
    dir_seq = tmp_path / "seq_prod"
    dir_par = tmp_path / "par_prod"
    dir_seq.mkdir()
    dir_par.mkdir()

    _run_build(
        dir_seq, workers=1,
        warmup_days=TEST_PRODUCTION_WARMUP_DAYS, chunk_days=TEST_PRODUCTION_CHUNK_DAYS,
    )
    _run_build(
        dir_par, workers=TEST_WORKERS_PAR,
        warmup_days=TEST_PRODUCTION_WARMUP_DAYS, chunk_days=TEST_PRODUCTION_CHUNK_DAYS,
    )

    _assert_builds_match(dir_seq, dir_par, label=f"warmup={TEST_PRODUCTION_WARMUP_DAYS}(production)")
