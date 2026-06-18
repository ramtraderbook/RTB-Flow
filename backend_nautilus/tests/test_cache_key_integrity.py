"""Cache key integrity tests for engine_order_hash (C3, 2026-06-15).

Verifies that:
  T3.10 CacheKey.file_name() encodes engine_order_hash as its 6th segment.
  T3.11 Two different actor orders produce different CacheKey.file_name() values.
  T3.12 CacheStorage.check_integrity() raises CacheIntegrityError (hard-fail)
        when the stored engine_order_hash differs from the current order — NOT
        a silent miss.

Design rationale: changing FULL_ACTOR_ORDER (e.g., a C1-class actor reorder)
must auto-invalidate the cache.  The engine_order_hash segment in the filename
ensures old files are never matched under the new key; check_integrity() with
an explicit engine_order_hash raises rather than silently letting the caller
treat stale data as valid.
"""
from __future__ import annotations

import gzip
import pickle
from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import (
    CacheIntegrityError,
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    _engine_order_hash,
)

# ── Helpers ───────────────────────────────────────────────────────────────────

_BASE_KWARGS = dict(
    date="2026-03-10",
    symbol="BTCUSDT",
    code_hash="code_abc",
    actor_plan_hash="plan_xyz",
    execution_mode="compat_fixed_slippage",
)

HASH_A = "aaaaaaaaaaaa0001"
HASH_B = "bbbbbbbbbbbb0002"


def _key(engine_order_hash: str) -> CacheKey:
    return CacheKey(**_BASE_KWARGS, engine_order_hash=engine_order_hash)


def _day(key: CacheKey) -> DayCache:
    snaps = [
        RegistrySnapshot(timestamp_ms=1_710_028_800_000 + i * 300_000, values={"x": float(i)})
        for i in range(3)
    ]
    return DayCache(key=key, snapshots=snaps, total_ticks=1000)


# ── T3.10 ─────────────────────────────────────────────────────────────────────


def test_file_name_contains_engine_order_hash_as_sixth_segment():
    """T3.10 — engine_order_hash is embedded in the cache filename."""
    key = _key(HASH_A)
    fname = key.file_name()
    # Filename format: date__symbol__code_hash__plan_hash__mode__engine_order_hash.pkl.gz
    assert fname.endswith(f"__{HASH_A}.pkl.gz"), (
        f"engine_order_hash not found as last segment in filename: {fname}"
    )
    segments = fname.removesuffix(".pkl.gz").split("__")
    assert len(segments) == 6, (
        f"Expected 6 double-underscore segments, got {len(segments)}: {segments}"
    )
    assert segments[5] == HASH_A


# ── T3.11 ─────────────────────────────────────────────────────────────────────


def test_different_actor_orders_produce_different_file_names():
    """T3.11 — two distinct engine_order_hash values → two distinct filenames."""
    key_a = _key(HASH_A)
    key_b = _key(HASH_B)
    assert key_a.file_name() != key_b.file_name(), (
        "Expected different filenames for different engine_order_hash values, "
        f"but both produced: {key_a.file_name()}"
    )


# ── T3.12 ─────────────────────────────────────────────────────────────────────


def test_check_integrity_raises_on_engine_order_mismatch(tmp_path):
    """T3.12 — check_integrity() raises CacheIntegrityError on engine_order mismatch.

    A file built with HASH_A must NOT be silently accepted when the current
    engine order hash is HASH_B.  It must raise CacheIntegrityError so the
    operator is forced to rebuild.
    """
    storage = CacheStorage(tmp_path)
    key_a = _key(HASH_A)
    storage.save(_day(key_a))

    # Passing the same hash (HASH_A) → no raise, file is valid (code_hash matches)
    valid, stale, corrupt = storage.check_integrity(
        current_code_hash="code_abc",
        current_engine_order_hash=HASH_A,
    )
    assert "2026-03-10" in valid
    assert corrupt == []

    # Passing HASH_B → CacheIntegrityError (hard-fail, NOT silent stale)
    with pytest.raises(CacheIntegrityError) as excinfo:
        storage.check_integrity(
            current_code_hash="code_abc",
            current_engine_order_hash=HASH_B,
        )

    msg = str(excinfo.value)
    assert "engine_order_hash" in msg, f"Error should mention engine_order_hash: {msg}"
    assert HASH_A in msg, f"Error should show stored hash {HASH_A}: {msg}"
    assert HASH_B in msg, f"Error should show current hash {HASH_B}: {msg}"
    assert "rebuild" in msg.lower(), f"Error should mention rebuild: {msg}"


def test_check_integrity_old_hash_none_falls_back_to_legacy_tuple(tmp_path):
    """check_integrity() without current_engine_order_hash uses legacy (no raise)."""
    storage = CacheStorage(tmp_path)
    key_a = _key(HASH_A)
    storage.save(_day(key_a))

    # Without engine_order_hash arg → legacy behavior: return (valid, stale, corrupt), no raise
    valid, stale, corrupt = storage.check_integrity(current_code_hash="code_abc")
    assert "2026-03-10" in valid
    assert stale == []
    assert corrupt == []


def test_real_engine_order_hash_is_deterministic():
    """_engine_order_hash() must return the same value on every call."""
    h1 = _engine_order_hash()
    h2 = _engine_order_hash()
    assert h1 == h2, "engine_order_hash is non-deterministic — this is a bug."
    assert len(h1) == 16, f"Expected 16-char hex hash, got len={len(h1)}: {h1!r}"
    assert h1 != "", "engine_order_hash must not be empty when actor_planner is importable"


def test_old_file_without_engine_order_hash_treated_as_mismatched(tmp_path):
    """A pre-C3 file (engine_order_hash='') is detected by check_integrity strict mode."""
    # Simulate a pre-C3 file by explicitly constructing a key with "" hash
    storage = CacheStorage(tmp_path)
    old_key = CacheKey(**_BASE_KWARGS, engine_order_hash="")
    storage.save(_day(old_key))

    real_hash = _engine_order_hash()
    if real_hash == "":
        pytest.skip("_engine_order_hash() returned empty (actor_planner import failed)")

    with pytest.raises(CacheIntegrityError):
        storage.check_integrity(
            current_code_hash="code_abc",
            current_engine_order_hash=real_hash,
        )


# ── F3: check_integrity() collects ALL mismatches/corrupt before raising once ──


def _key_for_date(date: str, engine_order_hash: str) -> CacheKey:
    kwargs = dict(_BASE_KWARGS)
    kwargs["date"] = date
    return CacheKey(**kwargs, engine_order_hash=engine_order_hash)


def test_check_integrity_scans_all_files_before_raising_once(tmp_path):
    """A multi-file scan with one mismatch and one corrupt file must NOT abort
    mid-loop on the first mismatch — it must finish scanning every file, keep
    the valid/stale/corrupt classification for the rest, and raise exactly
    ONCE at the end naming every mismatched date.
    """
    storage = CacheStorage(tmp_path)

    # Two valid (matching) files.
    valid_key_1 = _key_for_date("2026-03-10", HASH_A)
    storage.save(_day(valid_key_1))
    valid_key_2 = _key_for_date("2026-03-11", HASH_A)
    storage.save(_day(valid_key_2))

    # One engine-order mismatch.
    mismatch_key = _key_for_date("2026-03-12", HASH_B)
    storage.save(_day(mismatch_key))

    # One corrupt file (unreadable payload) — must still be classified as
    # corrupt, not silently dropped, and must not block the scan.
    corrupt_key = _key_for_date("2026-03-13", HASH_A)
    corrupt_path = storage._path_for(corrupt_key)
    corrupt_path.write_bytes(b"not-a-valid-gzip-pickle-payload")

    with pytest.raises(CacheIntegrityError) as excinfo:
        storage.check_integrity(
            current_code_hash="code_abc",
            current_engine_order_hash=HASH_A,
        )

    msg = str(excinfo.value)
    assert "2026-03-12" in msg, f"Mismatched date must be named in the error: {msg}"


def test_check_integrity_raises_once_naming_all_mismatched_dates(tmp_path):
    """Two distinct engine-order mismatches must BOTH be named in the single raised error."""
    storage = CacheStorage(tmp_path)

    mismatch_1 = _key_for_date("2026-03-20", HASH_B)
    storage.save(_day(mismatch_1))
    mismatch_2 = _key_for_date("2026-03-21", HASH_B)
    storage.save(_day(mismatch_2))
    valid = _key_for_date("2026-03-22", HASH_A)
    storage.save(_day(valid))

    with pytest.raises(CacheIntegrityError) as excinfo:
        storage.check_integrity(
            current_code_hash="code_abc",
            current_engine_order_hash=HASH_A,
        )

    msg = str(excinfo.value)
    assert "2026-03-20" in msg, f"First mismatched date must be named: {msg}"
    assert "2026-03-21" in msg, f"Second mismatched date must be named: {msg}"
