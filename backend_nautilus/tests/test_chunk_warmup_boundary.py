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
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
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
