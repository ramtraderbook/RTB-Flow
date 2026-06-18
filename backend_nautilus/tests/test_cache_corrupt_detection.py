"""Corrupt-cache-file surfacing tests (R1, R3).

R1: ``CacheStorage.check_integrity()`` MUST classify unreadable ``.pkl.gz``
files into a 3rd ``corrupt`` list instead of silently swallowing them with a
bare ``except Exception: continue``, and MUST emit an ERROR log line for each
corrupt entry.

R3: the same readability primitive (``CacheStorage._is_corrupt()``) is shared
by the build skip-guard so a corrupt-but-present artifact is never mistaken
for "already cached".
"""
from __future__ import annotations

import logging

from backend_nautilus.backtest.cache import (
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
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
