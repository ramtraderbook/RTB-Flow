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

FIX 1 / FIX 5 (JD round-1, CRITICAL/WARNING, both judges, confirmed): the
chunk-level guard above and the PER-DAY save-skip guard in ``_build_chunk``
now share ONE predicate, ``_day_cached_with_matching_warmup`` — previously
the per-day save-skip ignored warmup metadata entirely (bare
exists()/not-corrupt), so a stale-warmup day the chunk-level guard correctly
forced a rebuild for was silently re-skipped at save time (fresh replay
discarded, stale artifact kept). Folding ``NOT is_dead_day(...)`` into the
same predicate (FIX 5) means a dead-but-readable artifact is never treated
as valid coverage by either guard. The tests below exercise the per-day
predicate directly — this is the exact function BOTH skip-guards call.
"""
from __future__ import annotations

from pathlib import Path

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot
from scripts.build_cache_nautilus import (
    _chunk_fully_cached_with_matching_warmup,
    _day_cached_with_matching_warmup,
)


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


# ── FIX 1 (JD round-1, CRITICAL) — per-day skip-guard predicate ────────────
# These tests exercise ``_day_cached_with_matching_warmup`` DIRECTLY — the
# exact function the per-day save-skip in ``_build_chunk`` now calls (it used
# to be a bare exists()/not-corrupt check, ignoring warmup metadata).


def test_per_day_helper_rebuilds_on_warmup_mismatch(tmp_path: Path) -> None:
    """The per-day helper returns False (rebuild) when stored warmup_days
    mismatches the request — this is the exact regression FIX 1 closes: the
    chunk-level guard forces a rebuild, but the OLD per-day save-skip ignored
    this and re-skipped the freshly-replayed day, discarding it and keeping
    the stale artifact."""
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    _save_day(storage, key, warmup_days=14, chunk_start_day="2026-02-24")

    result = _day_cached_with_matching_warmup(
        storage, key, expected_warmup_days=60, expected_chunk_start_day="2026-01-09"
    )
    assert result is False, (
        "Per-day skip-guard must return False (rebuild) when stored "
        "warmup_days mismatches the request — a stale-warmup day must never "
        "be re-skipped after the chunk-level guard already decided to "
        "rebuild it."
    )


def test_per_day_helper_skips_on_warmup_match(tmp_path: Path) -> None:
    """The per-day helper returns True (skip) only when warmup_days AND
    chunk_start_day both match the request — the positive path must not
    regress into always-rebuilding."""
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    _save_day(storage, key, warmup_days=60, chunk_start_day="2026-01-09")

    result = _day_cached_with_matching_warmup(
        storage, key, expected_warmup_days=60, expected_chunk_start_day="2026-01-09"
    )
    assert result is True, (
        "Per-day skip-guard must return True (skip) when the stored "
        "warmup_days/chunk_start_day exactly match the request."
    )


def test_per_day_helper_rebuilds_on_chunk_start_day_mismatch(tmp_path: Path) -> None:
    """Same warmup_days count but a different chunk_start_day must also
    force a rebuild — both fields are part of the identity comparison, same
    as the chunk-level predicate."""
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    _save_day(storage, key, warmup_days=60, chunk_start_day="2026-01-09")

    result = _day_cached_with_matching_warmup(
        storage, key, expected_warmup_days=60, expected_chunk_start_day="2026-01-08"
    )
    assert result is False


def test_per_day_helper_rebuilds_on_missing_artifact(tmp_path: Path) -> None:
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    result = _day_cached_with_matching_warmup(
        storage, key, expected_warmup_days=60, expected_chunk_start_day="2026-01-09"
    )
    assert result is False


# ── FIX 5 (JD round-1, WARNING) — dead-day artifact must not be skip-guard
# ── coverage (composes with FIX 1's shared predicate) ───────────────────────


def test_per_day_helper_rebuilds_dead_but_readable_day(tmp_path: Path) -> None:
    """A dead-but-readable day (bars closed but every published value
    empty/None — WU5's ``is_dead_day`` predicate) must NOT be treated as
    valid skip-guard coverage: it must be rebuilt, which either heals it
    (transient failure) or fails loud again via the WU5 build-time gate
    (persistently dead) — either way the build converges instead of silently
    skipping the dead day forever."""
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    storage.save(
        DayCache(
            key=key,
            snapshots=[
                RegistrySnapshot(timestamp_ms=1, values={"vwap_5m": None}, metadata={}),
                RegistrySnapshot(timestamp_ms=2, values={}, metadata={}),
            ],
            total_ticks=0,
            metadata={"warmup_days": 60, "chunk_start_day": "2026-01-09"},
        )
    )

    result = _day_cached_with_matching_warmup(
        storage, key, expected_warmup_days=60, expected_chunk_start_day="2026-01-09"
    )
    assert result is False, (
        "A dead-but-readable day (every published value empty/None) must "
        "return False (rebuild) even when its warmup_days/chunk_start_day "
        "metadata matches the request."
    )


def test_per_day_helper_skips_alive_day_with_matching_warmup(tmp_path: Path) -> None:
    """Sanity check: a genuinely ALIVE day (at least one non-None value)
    with matching warmup metadata still skips — FIX 5's aliveness check must
    not over-trigger on legitimate coverage."""
    storage = CacheStorage(tmp_path)
    key = _make_key("2026-03-10")
    storage.save(
        DayCache(
            key=key,
            snapshots=[
                RegistrySnapshot(timestamp_ms=1, values={"vwap_5m": 95000.0}, metadata={}),
            ],
            total_ticks=0,
            metadata={"warmup_days": 60, "chunk_start_day": "2026-01-09"},
        )
    )

    result = _day_cached_with_matching_warmup(
        storage, key, expected_warmup_days=60, expected_chunk_start_day="2026-01-09"
    )
    assert result is True
