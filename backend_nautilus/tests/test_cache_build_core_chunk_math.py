"""PR1 — shared chunk/warmup math (``cache_build_core``) byte-identical to the
pre-refactor CLI ``_parse_dates``/``_chunk_days`` AND the facade's inline
``_dates()`` + chunk/warmup loop in ``nautilus_cache.py::build_nautilus_cache``.

These tests pin the OLD behavior (chunk-0 ``i > 0`` warmup guard, the
``chunk_size <= 0`` single-chunk branch, and per-chunk warmup-count tracking)
against the NEW shared functions in ``backend_nautilus.backtest.cache_build_core``,
so the extraction in design D1/PR1 cannot silently change output.

Fast tier — pure date arithmetic, no I/O, no Nautilus engine.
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

from backend_nautilus.backtest.cache_build_core import chunk_with_warmup, enumerate_days


def _old_parse_dates(from_s: str, to_s: str) -> list[tuple[str, int]]:
    """Pre-refactor CLI ``_parse_dates`` body — reference oracle."""
    dt = datetime.strptime(from_s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(to_s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    result = []
    while dt <= dt_end:
        result.append((dt.strftime("%Y-%m-%d"), int(dt.timestamp() * 1000)))
        dt += timedelta(days=1)
    return result


def _old_chunk_days(
    days: list[tuple[str, int]],
    chunk_size: int,
    warmup: int,
    return_warmup_counts: bool = False,
):
    """Pre-refactor CLI ``_chunk_days`` body — reference oracle."""
    if chunk_size <= 0:
        chunks = [days]
        warmup_counts = [0]
        return (chunks, warmup_counts) if return_warmup_counts else chunks

    chunks = []
    warmup_counts = []
    for i in range(0, len(days), chunk_size):
        raw = days[i:i + chunk_size]
        if warmup > 0 and i > 0:
            warmup_start = raw[0][1] - warmup * 86_400_000
            warmup_days = []
            w_dt = datetime.fromtimestamp(warmup_start / 1000, tz=timezone.utc)
            for w in range(warmup):
                warmup_days.append((w_dt.strftime("%Y-%m-%d"), int(w_dt.timestamp() * 1000)))
                w_dt += timedelta(days=1)
            chunks.append(warmup_days + raw)
            warmup_counts.append(warmup)
        else:
            chunks.append(raw)
            warmup_counts.append(0)

    return (chunks, warmup_counts) if return_warmup_counts else chunks


def _old_facade_dates(date_from: str, date_to: str) -> list[tuple[str, int]]:
    """Pre-refactor facade ``_dates()`` body — reference oracle."""
    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    days: list[tuple[str, int]] = []
    while dt <= dt_end:
        days.append((dt.strftime("%Y-%m-%d"), int(dt.timestamp() * 1000)))
        dt += timedelta(days=1)
    return days


def _old_facade_chunk_loop(
    all_days: list[tuple[str, int]],
    chunk_days: int,
    warmup_days: int,
):
    """Pre-refactor facade inline chunk/warmup loop (build_nautilus_cache,
    lines ~300-321) — reference oracle.
    """
    chunks: list[list[tuple[str, int]]] = []
    chunk_warmup_counts: list[int] = []
    for i in range(0, len(all_days), chunk_days):
        raw = all_days[i:i + chunk_days]
        if warmup_days > 0 and i > 0:
            warmup_start_ms = raw[0][1] - warmup_days * 86_400_000
            warmup_dt = datetime.fromtimestamp(warmup_start_ms / 1000, tz=timezone.utc)
            warmup: list[tuple[str, int]] = []
            for _ in range(warmup_days):
                warmup.append((warmup_dt.strftime("%Y-%m-%d"), int(warmup_dt.timestamp() * 1000)))
                warmup_dt += timedelta(days=1)
            chunks.append(warmup + raw)
            chunk_warmup_counts.append(warmup_days)
        else:
            chunks.append(raw)
            chunk_warmup_counts.append(0)
    return chunks, chunk_warmup_counts


def test_enumerate_days_matches_old_cli_parse_dates():
    got = enumerate_days("2026-03-01", "2026-03-10")
    want = _old_parse_dates("2026-03-01", "2026-03-10")
    assert got == want


def test_enumerate_days_matches_old_facade_dates():
    got = enumerate_days("2026-01-15", "2026-02-03")
    want = _old_facade_dates("2026-01-15", "2026-02-03")
    assert got == want


def test_enumerate_days_single_day():
    got = enumerate_days("2026-03-01", "2026-03-01")
    want = _old_parse_dates("2026-03-01", "2026-03-01")
    assert got == want == [("2026-03-01", int(
        datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp() * 1000
    ))]


def test_chunk_with_warmup_matches_old_cli_chunk_days_no_warmup_counts():
    days = enumerate_days("2026-03-01", "2026-03-10")
    got = chunk_with_warmup(days, chunk_size=5, warmup=3)
    want = _old_chunk_days(days, chunk_size=5, warmup=3)
    assert got == want


def test_chunk_with_warmup_matches_old_cli_chunk_days_with_warmup_counts():
    days = enumerate_days("2026-03-01", "2026-03-10")
    got = chunk_with_warmup(days, chunk_size=5, warmup=3, return_warmup_counts=True)
    want = _old_chunk_days(days, chunk_size=5, warmup=3, return_warmup_counts=True)
    assert got == want


def test_chunk_with_warmup_matches_old_facade_loop():
    days = enumerate_days("2026-01-01", "2026-03-31")
    got_chunks, got_counts = chunk_with_warmup(days, chunk_size=15, warmup=14, return_warmup_counts=True)
    want_chunks, want_counts = _old_facade_chunk_loop(days, chunk_days=15, warmup_days=14)
    assert got_chunks == want_chunks
    assert got_counts == want_counts


def test_chunk_with_warmup_chunk_zero_no_warmup_guard_preserved():
    """Chunk 0 (i == 0) must never get an injected warmup prefix, mirroring
    the original ``i > 0`` guard on both implementations.
    """
    days = enumerate_days("2026-03-01", "2026-03-10")
    chunks, counts = chunk_with_warmup(days, chunk_size=5, warmup=3, return_warmup_counts=True)
    assert len(chunks[0]) == 5
    assert counts[0] == 0
    assert len(chunks[1]) == 8
    assert counts[1] == 3


def test_chunk_with_warmup_chunk_size_non_positive_single_chunk_branch():
    """``chunk_size <= 0`` must collapse to a single chunk with all days and a
    single warmup_counts entry of 0 — preserves the CLI-only branch the
    facade never exercised (facade callers always pass a positive chunk_days).
    """
    days = enumerate_days("2026-03-01", "2026-03-05")
    got = chunk_with_warmup(days, chunk_size=0, warmup=3, return_warmup_counts=True)
    want = _old_chunk_days(days, chunk_size=0, warmup=3, return_warmup_counts=True)
    assert got == want == ([days], [0])

    got_neg = chunk_with_warmup(days, chunk_size=-1, warmup=3)
    want_neg = _old_chunk_days(days, chunk_size=-1, warmup=3)
    assert got_neg == want_neg == [days]


def test_chunk_with_warmup_zero_warmup_is_noop_across_chunks():
    days = enumerate_days("2026-03-01", "2026-03-10")
    got_chunks, got_counts = chunk_with_warmup(days, chunk_size=5, warmup=0, return_warmup_counts=True)
    want_chunks, want_counts = _old_chunk_days(days, chunk_size=5, warmup=0, return_warmup_counts=True)
    assert got_chunks == want_chunks
    assert got_counts == want_counts == [0, 0]


def test_chunk_with_warmup_multi_chunk_warmup_counts_all_equal_warmup():
    """Chunks 1+ must all report ``warmup`` (not inferred from chunk length) —
    guards against the historical len(chunk) > warmup misclassification bug.
    """
    days = enumerate_days("2026-01-01", "2026-04-30")  # 120 days
    chunks, counts = chunk_with_warmup(days, chunk_size=10, warmup=14, return_warmup_counts=True)
    assert counts[0] == 0
    assert all(c == 14 for c in counts[1:])
