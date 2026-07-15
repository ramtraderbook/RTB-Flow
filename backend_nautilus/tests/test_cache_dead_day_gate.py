"""WU5 (cribado-cache-hardening) — semantic non-emptiness (aliveness) gate.

Cache-resilience spec CR-7 (ADDED): a cached day whose registry snapshots
all carry empty ``values={}`` (bars closed but every value is missing) MUST
fail loudly — both at build time (before being marked valid) and at load
time (cache-mode evaluation must reject it). A day with ZERO snapshots (no
5m bar closes — e.g. a genuine data-gap day) is legitimately empty and must
NOT be flagged as dead — the discriminator is snapshot COUNT, not
value-presence alone (design.md Decision 3).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import (
    CacheDeadDayError,
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    is_dead_day,
)


def _make_key(date: str = "2026-03-10") -> CacheKey:
    return CacheKey(
        date=date,
        symbol="BTCUSDT",
        code_hash="deadbeef00000000",
        actor_plan_hash="cafebabe00000000",
        execution_mode="compat_fixed_slippage",
        engine_order_hash="feedface00000000",
    )


# ── 5.1 — is_dead_day predicate ─────────────────────────────────────────────


def test_zero_snapshots_is_not_dead():
    """No bars closed that day (legit data gap) — NOT dead."""
    assert is_dead_day([]) is False


def test_all_empty_values_dicts_is_dead():
    snapshots = [
        RegistrySnapshot(timestamp_ms=1000, values={}, metadata={}),
        RegistrySnapshot(timestamp_ms=2000, values={}, metadata={}),
    ]
    assert is_dead_day(snapshots) is True


def test_all_none_values_is_dead():
    """Every value inside every snapshot's values dict is None — still dead
    (bars closed, actors ran, but nothing usable was ever published)."""
    snapshots = [
        RegistrySnapshot(timestamp_ms=1000, values={"vwap_daily": None, "delta_5m": None}, metadata={}),
        RegistrySnapshot(timestamp_ms=2000, values={"vwap_daily": None}, metadata={}),
    ]
    assert is_dead_day(snapshots) is True


def test_at_least_one_real_value_is_alive():
    snapshots = [
        RegistrySnapshot(timestamp_ms=1000, values={"vwap_daily": None}, metadata={}),
        RegistrySnapshot(timestamp_ms=2000, values={"vwap_daily": 95000.0}, metadata={}),
    ]
    assert is_dead_day(snapshots) is False


def test_single_snapshot_with_real_value_is_alive():
    snapshots = [RegistrySnapshot(timestamp_ms=1000, values={"delta_5m": 1.5}, metadata={})]
    assert is_dead_day(snapshots) is False


def test_single_snapshot_all_empty_is_dead():
    snapshots = [RegistrySnapshot(timestamp_ms=1000, values={}, metadata={})]
    assert is_dead_day(snapshots) is True


def test_dict_form_snapshots_also_supported():
    """is_dead_day must also accept raw dict-shaped snapshots (as read back
    from a stored artifact, mirroring the (ts, values, metadata) tuple shape)."""
    alive = [{"values": {"vwap_daily": 1.0}}, {"values": {}}]
    dead = [{"values": {}}, {"values": None}]
    assert is_dead_day(alive) is False
    assert is_dead_day(dead) is True


# ── 5.3 — load-time gate (load_strict) ──────────────────────────────────────


def test_load_strict_rejects_all_empty_stored_artifact(tmp_path: Path):
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day = DayCache(
        key=key,
        snapshots=[
            RegistrySnapshot(timestamp_ms=1000, values={}, metadata={}),
            RegistrySnapshot(timestamp_ms=2000, values={}, metadata={}),
        ],
        total_ticks=100,
    )
    storage.save(day)

    with pytest.raises(CacheDeadDayError):
        storage.load_strict(key)


def test_load_strict_accepts_alive_artifact(tmp_path: Path):
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day = DayCache(
        key=key,
        snapshots=[
            RegistrySnapshot(timestamp_ms=1000, values={"vwap_daily": 95000.0}, metadata={}),
            RegistrySnapshot(timestamp_ms=2000, values={"vwap_daily": 95010.0}, metadata={}),
        ],
        total_ticks=100,
    )
    storage.save(day)

    loaded = storage.load_strict(key)
    assert loaded.key.date == key.date


def test_load_strict_accepts_legit_zero_snapshot_day(tmp_path: Path):
    """A day with ZERO snapshots (no bars closed) must still load fine —
    not treated as dead."""
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day = DayCache(key=key, snapshots=[], total_ticks=0)
    storage.save(day)

    loaded = storage.load_strict(key)
    assert loaded.snapshots == []


def test_load_lenient_also_returns_none_for_dead_artifact(tmp_path: Path):
    """WU5 (design decision 3): load() is documented as readability-only and
    is explicitly OUT of scope for the aliveness gate (only load_strict()
    gates on it) — this regression guard locks that boundary: a dead-but-
    readable artifact must still load() successfully (non-strict path
    unaffected)."""
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day = DayCache(
        key=key,
        snapshots=[RegistrySnapshot(timestamp_ms=1000, values={}, metadata={})],
        total_ticks=50,
    )
    storage.save(day)

    loaded = storage.load(key)
    assert loaded is not None, (
        "load() (non-strict) must stay unaffected by the aliveness gate — "
        "only load_strict() enforces it, per design.md Decision 3."
    )


# ── 5.8 — _is_corrupt() must NOT be touched by the aliveness gate ─────────


def test_is_corrupt_stays_readability_only(tmp_path: Path):
    """_is_corrupt() must remain a pure readability check — a dead-but-
    readable artifact must NOT be flagged corrupt (that would conflate two
    different failure classes and break the skip-guard's existing contract)."""
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day = DayCache(
        key=key,
        snapshots=[RegistrySnapshot(timestamp_ms=1000, values={}, metadata={})],
        total_ticks=50,
    )
    storage.save(day)

    path = storage._path_for(key)
    assert storage._is_corrupt(path) is False, (
        "_is_corrupt() must stay readability-only (no aliveness minimum) — "
        "see cache.py:678-682 docstring; aliveness lives ONLY in load_strict()."
    )
