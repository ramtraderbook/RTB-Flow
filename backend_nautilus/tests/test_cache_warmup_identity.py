"""WU3 (cribado-cache-hardening) — warmup is part of cache artifact identity.

Two cache builds for the same day/code_hash/actor_plan_hash but DIFFERENT
--warmup-days must NOT be treated as the same cached artifact by the
chunk-level skip-guard (cache-key-integrity spec, "Warmup Days Are Part of
Cache Artifact Identity"). ``CacheKey``'s filename identity intentionally
stays unchanged (code_hash/actor_plan_hash/execution_mode/engine_order_hash
only, decision 2 in design.md) — instead the skip-guard predicate compares
the stored ``warmup_days``/``chunk_start_day`` metadata against the
CURRENTLY REQUESTED chunk's values.

Tested directly against the extracted predicate
``scripts.build_cache_nautilus._chunk_fully_cached_with_matching_warmup`` —
this is the exact function the chunk-level skip-guard calls BEFORE any
Nautilus engine import, so it is fully sys-py testable without
``nautilus_trader``.
"""
from __future__ import annotations

from pathlib import Path

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache
from scripts.build_cache_nautilus import _chunk_fully_cached_with_matching_warmup


def _make_key(date: str) -> CacheKey:
    return CacheKey(
        date=date,
        symbol="BTCUSDT",
        code_hash="deadbeef00000000",
        actor_plan_hash="cafebabe00000000",
        execution_mode="compat_fixed_slippage",
        engine_order_hash="feedface00000000",
    )


def _save_day(storage: CacheStorage, key: CacheKey, *, warmup_days: int, chunk_start_day: str) -> None:
    storage.save(
        DayCache(
            key=key,
            snapshots=[],
            total_ticks=0,
            metadata={
                "warmup_days": warmup_days,
                "chunk_start_day": chunk_start_day,
            },
        )
    )


def test_different_warmup_forces_rebuild(tmp_path: Path) -> None:
    """A day cached with warmup_days=14 must NOT satisfy a warmup_days=60 request."""
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    _save_day(storage, key, warmup_days=14, chunk_start_day="2026-02-24")

    matches = _chunk_fully_cached_with_matching_warmup(
        storage, [key], expected_warmup_days=60, expected_chunk_start_day="2026-01-09"
    )
    assert matches is False, (
        "A day cached under warmup_days=14 must NOT be treated as satisfying "
        "a warmup_days=60 rebuild request — the skip-guard must force a rebuild."
    )


def test_same_warmup_still_skips(tmp_path: Path) -> None:
    """A day cached with warmup_days=60/chunk_start_day matching the request
    IS still treated as current — the skip-guard's positive path must not
    regress into always-rebuilding."""
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    _save_day(storage, key, warmup_days=60, chunk_start_day="2026-01-09")

    matches = _chunk_fully_cached_with_matching_warmup(
        storage, [key], expected_warmup_days=60, expected_chunk_start_day="2026-01-09"
    )
    assert matches is True, (
        "Same warmup_days/chunk_start_day as the request must still be "
        "treated as already cached (skip-guard positive path)."
    )


def test_missing_artifact_forces_rebuild(tmp_path: Path) -> None:
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    matches = _chunk_fully_cached_with_matching_warmup(
        storage, [key], expected_warmup_days=60, expected_chunk_start_day="2026-01-09"
    )
    assert matches is False


def test_legacy_artifact_missing_warmup_metadata_forces_rebuild(tmp_path: Path) -> None:
    """An artifact saved before this WU (no warmup_days/chunk_start_day keys
    at all) must fail-closed to a rebuild rather than silently being trusted."""
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    storage.save(DayCache(key=key, snapshots=[], total_ticks=0, metadata={}))

    matches = _chunk_fully_cached_with_matching_warmup(
        storage, [key], expected_warmup_days=60, expected_chunk_start_day="2026-01-09"
    )
    assert matches is False


def test_mismatched_chunk_start_day_alone_forces_rebuild(tmp_path: Path) -> None:
    """Same warmup_days count but a different chunk_start_day (e.g. a
    continuation-range build with --warmup-before-from) must also count as
    a mismatch — both fields are part of the identity comparison."""
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    _save_day(storage, key, warmup_days=60, chunk_start_day="2026-01-09")

    matches = _chunk_fully_cached_with_matching_warmup(
        storage, [key], expected_warmup_days=60, expected_chunk_start_day="2026-01-08"
    )
    assert matches is False


def test_multi_day_chunk_all_must_match(tmp_path: Path) -> None:
    """When cached_keys spans multiple days, EVERY day must match — one
    mismatched day is enough to force the whole chunk to rebuild."""
    storage = CacheStorage(tmp_path)
    key1 = _make_key("2026-03-10")
    key2 = _make_key("2026-03-11")
    _save_day(storage, key1, warmup_days=60, chunk_start_day="2026-01-09")
    _save_day(storage, key2, warmup_days=14, chunk_start_day="2026-01-09")  # mismatch

    matches = _chunk_fully_cached_with_matching_warmup(
        storage, [key1, key2], expected_warmup_days=60, expected_chunk_start_day="2026-01-09"
    )
    assert matches is False
