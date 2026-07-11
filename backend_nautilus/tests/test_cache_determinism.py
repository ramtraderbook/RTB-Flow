"""R1-004 — cache build determinism: byte-identical .pkl.gz across two saves.

Before the fix, ``CacheStorage._atomic_write`` used ``gzip.GzipFile(..., mode="wb")``
without pinning ``mtime``, so the gzip header embedded the current wall-clock
time — two builds of the SAME range/day produced byte-DIFFERENT ``.pkl.gz``
files purely from timing, even though the pickled payload was identical. This
breaks any byte-diff/hash-based determinism check across two builds.

Fix: ``_atomic_write`` now passes ``mtime=0`` to ``gzip.GzipFile``, pinning the
header field to a constant. This test saves the SAME ``DayCache`` twice (with
a real wall-clock gap in between) to two different paths and asserts the two
files are byte-identical.
"""
from __future__ import annotations

import time

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot


def _make_day_cache() -> DayCache:
    key = CacheKey(
        date="2026-03-10",
        symbol="BTCUSDT",
        code_hash="code_abc",
        actor_plan_hash="plan_xyz",
        execution_mode="compat_fixed_slippage",
        engine_order_hash="hash_001",
    )
    snapshots = [
        RegistrySnapshot(timestamp_ms=1_710_028_800_000 + i * 300_000, values={"x": float(i)})
        for i in range(3)
    ]
    return DayCache(key=key, snapshots=snapshots, total_ticks=1000)


def test_same_day_cache_saved_twice_is_byte_identical(tmp_path):
    """Two saves of the SAME DayCache to two different dirs must be byte-identical,
    even with a real wall-clock gap between the two writes (R1-004 fix)."""
    dir_a = tmp_path / "build_a"
    dir_b = tmp_path / "build_b"
    dir_a.mkdir()
    dir_b.mkdir()

    day_cache = _make_day_cache()

    storage_a = CacheStorage(dir_a)
    storage_a.save(day_cache)

    # Force a real wall-clock gap so a pre-fix build would embed a different
    # gzip MTIME header.
    time.sleep(1.1)

    storage_b = CacheStorage(dir_b)
    storage_b.save(day_cache)

    path_a = storage_a._path_for(day_cache.key)
    path_b = storage_b._path_for(day_cache.key)

    bytes_a = path_a.read_bytes()
    bytes_b = path_b.read_bytes()

    assert bytes_a == bytes_b, (
        "Two saves of the identical DayCache produced different bytes — gzip "
        "MTIME header (or some other non-deterministic source) leaked into "
        "the cache artifact."
    )
