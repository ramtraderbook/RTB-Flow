"""R2 — ``NautilusCacheStorage.check_integrity()`` propagates the engine-order hash.

Before this fix, the public compatibility wrapper called
``self._storage.check_integrity(current_hash)`` WITHOUT
``current_engine_order_hash``, which meant the C3 guard (raising
``CacheIntegrityError`` on actor-order mismatch) never fired through this
path — dead code, zero callers today, but silently unsafe if anything ever
calls it. This test proves the wrapper now reaches the guard.
"""
from __future__ import annotations

import pytest

from backend_nautilus.backtest.cache import (
    CacheIntegrityError,
    CacheKey,
    DayCache,
    RegistrySnapshot,
    _engine_order_hash,
)
from backend_nautilus.backtest.nautilus_cache import NautilusCacheStorage


def _day_for(date: str, code_hash: str, engine_order_hash: str) -> DayCache:
    key = CacheKey(
        date=date,
        symbol="BTCUSDT",
        code_hash=code_hash,
        actor_plan_hash="plan_xyz",
        execution_mode="compat_fixed_slippage",
        engine_order_hash=engine_order_hash,
    )
    snaps = [
        RegistrySnapshot(timestamp_ms=1_710_028_800_000 + i * 300_000, values={"x": float(i)})
        for i in range(3)
    ]
    return DayCache(key=key, snapshots=snaps, total_ticks=1000)


def test_wrapper_raises_on_actor_order_mismatch(tmp_path):
    """A stored cache built under a stale engine_order_hash raises through the wrapper."""
    wrapper = NautilusCacheStorage(cache_dir=tmp_path)
    stale_hash = "deadbeefdeadbee1"
    day = _day_for("2026-03-15", code_hash="code_abc", engine_order_hash=stale_hash)
    wrapper._storage.save(day)

    with pytest.raises(CacheIntegrityError):
        wrapper.check_integrity("code_abc")


def test_wrapper_does_not_raise_for_legitimate_current_cache(tmp_path):
    """A cache built with the CURRENT engine_order_hash does not raise."""
    wrapper = NautilusCacheStorage(cache_dir=tmp_path)
    current_hash = _engine_order_hash()
    day = _day_for("2026-03-16", code_hash="code_abc", engine_order_hash=current_hash)
    wrapper._storage.save(day)

    valid, stale, corrupt = wrapper.check_integrity("code_abc")

    assert "2026-03-16" in valid
    assert corrupt == []
