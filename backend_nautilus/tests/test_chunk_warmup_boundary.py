"""PR1 (F1) — chunk-0 warmup-injection fidelity for scripts/build_cache_nautilus.py.

``_chunk_days`` injected ``warmup`` leading days into EVERY chunk, including
chunk 0. The facade (``backend_nautilus/backtest/nautilus_cache.py::build_nautilus_cache``)
only injects warmup into chunks where ``i > 0`` — chunk 0 starts cold, exactly
matching a fresh ``[date_from, date_to]`` replay with no warmup at all. The CLI's
behavior diverged from the facade's, so a chunk-0 cached day built via the CLI did
NOT match the canonical facade build for the same range — a build-fidelity bug,
not just a cosmetic one.

These are pure date-arithmetic unit tests on ``_chunk_days`` — no I/O, no replay,
no Nautilus engine. Fast tier.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
for _p in [str(_NAUTILUS_ROOT), str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scripts.build_cache_nautilus import _chunk_days, _parse_dates


def _days(date_from: str, date_to: str) -> list[tuple[str, int]]:
    return _parse_dates(date_from, date_to)


def test_chunk_zero_has_no_injected_warmup_prefix():
    """Chunk 0 must start cold — no warmup days prepended, mirroring the facade's
    ``i > 0`` guard. A fresh [date_from, date_to] replay never has pre-range warmup
    for its first segment, so the CLI's chunk 0 must not either.
    """
    days = _days("2026-03-01", "2026-03-10")  # 10 days
    chunks = _chunk_days(days, chunk_size=5, warmup=3)

    assert len(chunks) == 2
    chunk0, chunk1 = chunks

    # Chunk 0: exactly the 5 requested days, no warmup prefix.
    assert len(chunk0) == 5
    assert chunk0[0][0] == "2026-03-01"
    assert chunk0[-1][0] == "2026-03-05"


def test_chunk_one_plus_has_exact_warmup_prefix():
    """Chunks after the first must have exactly ``warmup`` leading days prepended,
    ending the day before the chunk's first requested day (continuous backward).
    """
    days = _days("2026-03-01", "2026-03-10")  # 10 days
    chunks = _chunk_days(days, chunk_size=5, warmup=3)

    chunk1 = chunks[1]
    # 3 warmup days + 5 requested days = 8 total.
    assert len(chunk1) == 8
    # Warmup days are 2026-03-03, 02-04(wait: continuous backward from 03-06)
    # First requested day of chunk 1 is 2026-03-06; warmup must be the 3 days
    # immediately preceding it: 03-03, 03-04, 03-05.
    assert chunk1[0][0] == "2026-03-03"
    assert chunk1[1][0] == "2026-03-04"
    assert chunk1[2][0] == "2026-03-05"
    # Then the requested days start.
    assert chunk1[3][0] == "2026-03-06"
    assert chunk1[-1][0] == "2026-03-10"


def test_chunk_days_returns_warmup_counts_per_chunk():
    """``_chunk_days`` must expose how many leading days in each chunk are
    injected warmup (not part of the user-requested range) — chunk 0 is always 0,
    chunks 1+ equal ``warmup``. Mirrors the facade's explicit ``chunk_warmup_counts``
    tracking (nautilus_cache.py) instead of inferring it from chunk length, which
    silently misclassifies real requested days as warmup whenever a chunk's own
    slice happens to be longer than ``warmup``.
    """
    days = _days("2026-03-01", "2026-03-10")  # 10 days
    chunks, warmup_counts = _chunk_days(days, chunk_size=5, warmup=3, return_warmup_counts=True)

    assert len(chunks) == len(warmup_counts) == 2
    assert warmup_counts[0] == 0
    assert warmup_counts[1] == 3


def test_chunk_zero_no_warmup_when_warmup_disabled():
    """warmup=0 must produce identical chunks regardless of chunk index (no-op)."""
    days = _days("2026-03-01", "2026-03-10")
    chunks, warmup_counts = _chunk_days(days, chunk_size=5, warmup=0, return_warmup_counts=True)

    assert len(chunks[0]) == 5
    assert len(chunks[1]) == 5
    assert warmup_counts == [0, 0]


# ── R1-001 — warmup_before_first (range-driver continuation fix) ──────────


def test_default_call_byte_identical_to_before_warmup_before_first():
    """warmup_before_first defaults to 0 — must NOT change existing behavior
    at all (chunk 0 stays cold, chunks 1+ unaffected)."""
    days = _days("2026-03-01", "2026-03-10")
    chunks_default, counts_default = _chunk_days(
        days, chunk_size=5, warmup=3, return_warmup_counts=True
    )
    chunks_explicit_zero, counts_explicit_zero = _chunk_days(
        days, chunk_size=5, warmup=3, return_warmup_counts=True, warmup_before_first=0
    )
    assert chunks_default == chunks_explicit_zero
    assert counts_default == counts_explicit_zero
    assert counts_default[0] == 0


def test_warmup_before_first_injects_prefix_into_chunk_zero():
    """warmup_before_first > 0 must inject a leading warmup prefix into chunk 0,
    computed identically to the i>0 branch (continuous backward from chunk 0's
    first requested day), and warmup_counts[0] must reflect it."""
    days = _days("2026-03-01", "2026-03-10")  # 10 days
    chunks, counts = _chunk_days(
        days, chunk_size=5, warmup=3, return_warmup_counts=True, warmup_before_first=14
    )

    chunk0 = chunks[0]
    # 14 warmup days + 5 requested days = 19 total.
    assert len(chunk0) == 19
    assert counts[0] == 14
    # Warmup days are the 14 days immediately preceding 2026-03-01, i.e.
    # 2026-02-15 .. 2026-02-28.
    assert chunk0[0][0] == "2026-02-15"
    assert chunk0[13][0] == "2026-02-28"
    assert chunk0[14][0] == "2026-03-01"  # first requested day, unshifted
    assert chunk0[-1][0] == "2026-03-05"


def test_warmup_before_first_leaves_chunks_one_plus_unchanged():
    """Chunks i>=1 must be IDENTICAL whether or not warmup_before_first is set —
    only chunk 0 is affected."""
    days = _days("2026-03-01", "2026-03-10")
    chunks_a, counts_a = _chunk_days(days, chunk_size=5, warmup=3, return_warmup_counts=True)
    chunks_b, counts_b = _chunk_days(
        days, chunk_size=5, warmup=3, return_warmup_counts=True, warmup_before_first=14
    )

    assert chunks_a[1:] == chunks_b[1:]
    assert counts_a[1:] == counts_b[1:]
    # Only chunk 0 differs.
    assert chunks_a[0] != chunks_b[0]
    assert counts_a[0] != counts_b[0]


def test_warmup_before_first_single_chunk_branch():
    """chunk_size<=0 collapses to one chunk (CLI-only branch) — warmup_before_first
    must still inject a prefix into that single chunk and set its count."""
    days = _days("2026-03-01", "2026-03-05")  # 5 days
    chunks, counts = _chunk_days(
        days, chunk_size=0, warmup=0, return_warmup_counts=True, warmup_before_first=3
    )

    assert len(chunks) == 1
    assert counts == [3]
    chunk0 = chunks[0]
    assert len(chunk0) == 8  # 3 warmup + 5 requested
    assert chunk0[0][0] == "2026-02-26"
    assert chunk0[2][0] == "2026-02-28"
    assert chunk0[3][0] == "2026-03-01"
