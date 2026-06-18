"""Corrupt-cache-file surfacing tests (R1, R3, F2).

R1: ``CacheStorage.check_integrity()`` MUST classify unreadable ``.pkl.gz``
files into a 3rd ``corrupt`` list instead of silently swallowing them with a
bare ``except Exception: continue``, and MUST emit an ERROR log line for each
corrupt entry.

R3: the same readability primitive (``CacheStorage._is_corrupt()``) is shared
by the build skip-guard so a corrupt-but-present artifact is never mistaken
for "already cached".

F2: ``CacheStorage.load()`` MUST NOT crash on a corrupt/unreadable artifact —
it must treat corrupt exactly like missing/stale (return ``None`` + WARNING
log). ``dates_missing_in_cache()`` MUST treat a corrupt-but-present file as
missing (not cached), so an incremental build rebuilds it.
"""
from __future__ import annotations

import logging

from backend_nautilus.backtest.cache import (
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    dates_missing_in_cache,
)

_BASE_KWARGS = dict(
    symbol="BTCUSDT",
    code_hash="code_abc",
    actor_plan_hash="plan_xyz",
    execution_mode="compat_fixed_slippage",
)


def _key(date: str, engine_order_hash: str = "hash_current") -> CacheKey:
    return CacheKey(date=date, engine_order_hash=engine_order_hash, **_BASE_KWARGS)


def _day(key: CacheKey) -> DayCache:
    snaps = [
        RegistrySnapshot(timestamp_ms=1_710_028_800_000 + i * 300_000, values={"x": float(i)})
        for i in range(3)
    ]
    return DayCache(key=key, snapshots=snaps, total_ticks=1000)


def test_check_integrity_partitions_corrupt_file_into_corrupt_list(tmp_path, caplog):
    """A valid file, a stale file, and a corrupted file are correctly partitioned."""
    storage = CacheStorage(tmp_path)

    valid_key = _key("2026-03-10")
    storage.save(_day(valid_key))

    stale_key = _key("2026-03-11")
    storage.save(_day(stale_key))

    corrupt_key = _key("2026-03-12")
    corrupt_path = storage._path_for(corrupt_key)
    corrupt_path.write_bytes(b"not-a-valid-gzip-pickle-payload")

    with caplog.at_level(logging.ERROR):
        valid, stale, corrupt = storage.check_integrity(current_code_hash="code_abc")

    assert "2026-03-10" in valid
    assert "2026-03-11" in valid  # code_hash matches; engine_order_hash check not requested
    assert "2026-03-12" in corrupt
    assert "2026-03-12" not in valid
    assert "2026-03-12" not in stale
    assert any(
        record.levelno == logging.ERROR and "2026-03-12" in record.getMessage()
        for record in caplog.records
    ), "Expected an ERROR log line mentioning the corrupt file's date"


def test_check_integrity_healthy_only_directory_unaffected():
    """Regression guard: a directory with only healthy caches behaves as before."""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        storage = CacheStorage(Path(tmp))
        key_a = _key("2026-03-10")
        storage.save(_day(key_a))

        valid, stale, corrupt = storage.check_integrity(current_code_hash="code_abc")

        assert "2026-03-10" in valid
        assert stale == []
        assert corrupt == []


def test_is_corrupt_true_for_unreadable_file(tmp_path):
    """``_is_corrupt()`` returns True for a file that cannot be read as pickle+gzip."""
    storage = CacheStorage(tmp_path)
    key = _key("2026-03-13")
    bad_path = storage._path_for(key)
    bad_path.write_bytes(b"garbage")

    assert storage._is_corrupt(bad_path) is True


def test_is_corrupt_false_for_healthy_file(tmp_path):
    """``_is_corrupt()`` returns False for a healthy, readable artifact."""
    storage = CacheStorage(tmp_path)
    key = _key("2026-03-14")
    storage.save(_day(key))
    path = storage._path_for(key)

    assert storage._is_corrupt(path) is False


# ── F2: load() corrupt-safe + dates_missing_in_cache corrupt-aware ──────────


def test_load_returns_none_for_corrupt_exact_match_path(tmp_path, caplog):
    """``load()`` must not crash when the exact-match path is corrupt — return None."""
    storage = CacheStorage(tmp_path)
    key = _key("2026-03-15")
    corrupt_path = storage._path_for(key)
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_bytes(b"not-a-valid-gzip-pickle-payload")

    with caplog.at_level(logging.WARNING):
        result = storage.load(key)

    assert result is None
    assert any(
        record.levelno == logging.WARNING for record in caplog.records
    ), "Expected a WARNING log when load() skips a corrupt exact-match file"


def test_load_returns_none_for_corrupt_candidate_path(tmp_path, caplog):
    """``load()`` must not crash when the stale-candidate path (different key, same date) is corrupt."""
    storage = CacheStorage(tmp_path)
    requested = _key("2026-03-16", engine_order_hash="hash_current")
    # Write a file under a DIFFERENT key for the same date — exact path won't
    # exist, so load() falls back to _candidate_paths_for_date(), which is
    # also corrupt here.
    stale_candidate_key = _key("2026-03-16", engine_order_hash="hash_old")
    candidate_path = storage._path_for(stale_candidate_key)
    candidate_path.parent.mkdir(parents=True, exist_ok=True)
    candidate_path.write_bytes(b"garbage-not-pickle")

    with caplog.at_level(logging.WARNING):
        result = storage.load(requested)

    assert result is None
    assert any(
        record.levelno == logging.WARNING for record in caplog.records
    ), "Expected a WARNING log when load() skips a corrupt stale-candidate file"


def test_load_still_loads_valid_warmup_zero_cache(tmp_path):
    """Regression guard: a VALID warmup_days=0 cache must still load exactly as before."""
    storage = CacheStorage(tmp_path)
    key = _key("2026-03-17")
    day = _day(key)
    storage.save(day)

    loaded = storage.load(key)

    assert loaded is not None
    assert loaded.key == key
    assert [s.timestamp_ms for s in loaded.snapshots] == [s.timestamp_ms for s in day.snapshots]


def test_dates_missing_in_cache_treats_corrupt_file_as_missing(tmp_path):
    """A corrupt-but-present file for a requested date counts as missing (rebuild)."""
    from backend_nautilus.backtest.cache import _engine_order_hash

    storage = CacheStorage(tmp_path)
    # dates_missing_in_cache() builds its CacheKey without an explicit
    # engine_order_hash, so it falls back to the real current hash — the
    # corrupt fixture must be written under that SAME key for the exact-path
    # branch to be exercised (otherwise it would just look "missing" via the
    # ordinary stale-key path, not via corruption).
    key = CacheKey(date="2026-03-18", engine_order_hash=_engine_order_hash(), **_BASE_KWARGS)
    corrupt_path = storage._path_for(key)
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_bytes(b"corrupt-payload")

    missing = dates_missing_in_cache(
        storage=storage,
        dates=["2026-03-18"],
        symbol=_BASE_KWARGS["symbol"],
        code_hash=_BASE_KWARGS["code_hash"],
        actor_plan_hash=_BASE_KWARGS["actor_plan_hash"],
        execution_mode=_BASE_KWARGS["execution_mode"],
    )

    assert "2026-03-18" in missing


def test_dates_missing_in_cache_valid_file_not_reported_missing(tmp_path):
    """Regression guard: a VALID cached date is never reported as missing."""
    from backend_nautilus.backtest.cache import _engine_order_hash

    storage = CacheStorage(tmp_path)
    key = CacheKey(date="2026-03-19", engine_order_hash=_engine_order_hash(), **_BASE_KWARGS)
    storage.save(_day(key))

    missing = dates_missing_in_cache(
        storage=storage,
        dates=["2026-03-19"],
        symbol=_BASE_KWARGS["symbol"],
        code_hash=_BASE_KWARGS["code_hash"],
        actor_plan_hash=_BASE_KWARGS["actor_plan_hash"],
        execution_mode=_BASE_KWARGS["execution_mode"],
    )

    assert "2026-03-19" not in missing
