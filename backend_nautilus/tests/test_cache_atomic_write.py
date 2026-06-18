"""PR2/E — atomic cache write via tmp file + os.replace().

Before the fix, ``CacheStorage.save()`` wrote directly to the final
``.pkl.gz`` path with ``gzip.open(path, "wb")``. If the process was
interrupted mid-write (crash, kill -9, power loss), a partially-written
file would remain at the final path. ``CacheStorage.exists()`` only checks
``path.exists()``, so a truncated/corrupt file would be reported as a
valid cache hit, and loading it would raise deep inside the evaluator
instead of triggering a clean rebuild.

The fix writes to a temporary file in the SAME directory (so os.replace()
stays atomic on POSIX and is rename-replace on Windows), flushes + fsyncs,
then calls ``os.replace()`` onto the final path. An interrupted write
never produces a file at the final path at all.
"""
from __future__ import annotations

import gzip
import pickle
from pathlib import Path
from unittest.mock import patch

import pytest

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot


def _make_key(date: str = "2026-03-10") -> CacheKey:
    return CacheKey(
        date=date,
        symbol="BTCUSDT",
        code_hash="deadbeef12345678",
        actor_plan_hash="abc123",
        execution_mode="compat_fixed_slippage",
    )


def _make_day_cache(key: CacheKey) -> DayCache:
    return DayCache(
        key=key,
        snapshots=[RegistrySnapshot(timestamp_ms=1000, values={"vwap_5m": 95000.0})],
        total_ticks=42,
    )


# ── T-E.1: successful save produces a loadable file via os.replace ────────────


def test_successful_save_produces_loadable_file(tmp_path):
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day_cache = _make_day_cache(key)

    storage.save(day_cache)

    final_path = storage._path_for(key)
    assert final_path.exists(), "save() must produce the final cache file"

    with gzip.open(str(final_path), "rb") as f:
        data = pickle.load(f)
    assert data["key"]["date"] == "2026-03-10"
    assert data["total_ticks"] == 42

    # No leftover tmp files in the cache dir after a successful save.
    leftover_tmp = list(tmp_path.glob("*.tmp*")) + list(tmp_path.glob(".tmp_*"))
    assert leftover_tmp == [], f"Temp file(s) leaked after successful save: {leftover_tmp}"


# ── T-E.2: interrupted write leaves no valid file at the final path ───────────


def test_interrupted_write_leaves_no_valid_file_at_final_path(tmp_path):
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day_cache = _make_day_cache(key)
    final_path = storage._path_for(key)

    # Simulate a crash mid-dump: pickle.dump raises after the tmp file is
    # opened but before os.replace() is reached.
    with patch("backend_nautilus.backtest.cache.pickle.dump", side_effect=OSError("simulated crash")):
        with pytest.raises(OSError):
            storage.save(day_cache)

    assert not final_path.exists(), (
        "An interrupted write must NOT leave a file at the final cache path — "
        "exists() would otherwise report a corrupt/partial file as a valid cache hit."
    )

    # No orphaned tmp file should remain either (cleanup on failure).
    leftover_tmp = [p for p in tmp_path.iterdir() if p != final_path]
    assert leftover_tmp == [], f"Orphaned tmp file(s) left behind after failed save: {leftover_tmp}"


# ── T-E.3: a failed save does not block a subsequent clean rebuild ────────────


def test_failed_save_does_not_block_subsequent_rebuild(tmp_path):
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day_cache = _make_day_cache(key)

    with patch("backend_nautilus.backtest.cache.pickle.dump", side_effect=OSError("simulated crash")):
        with pytest.raises(OSError):
            storage.save(day_cache)

    assert not storage.exists(key), "exists() must report MISS after a failed/interrupted save"

    # Now retry without the fault injected — must succeed cleanly.
    storage.save(day_cache)
    assert storage.exists(key)
    loaded = storage.load(key)
    assert loaded is not None
    assert loaded.total_ticks == 42


# ── T-E.4: save_empty() also goes through the atomic path ─────────────────────


def test_save_empty_is_atomic_too(tmp_path):
    storage = CacheStorage(tmp_path)
    key = _make_key(date="2026-03-11")

    with patch("backend_nautilus.backtest.cache.pickle.dump", side_effect=OSError("simulated crash")):
        with pytest.raises(OSError):
            storage.save_empty(key)

    final_path = storage._path_for(key)
    assert not final_path.exists()

    storage.save_empty(key)
    assert storage.exists(key)
