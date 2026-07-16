from __future__ import annotations

from backend_nautilus.backtest.cache import (
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    dates_missing_in_cache,
)


def test_incremental_build_returns_only_missing_dates(tmp_path):
    storage = CacheStorage(tmp_path)
    key = CacheKey(
        date="2026-03-10",
        symbol="BTCUSDT",
        code_hash="hash1",
        actor_plan_hash="plan1",
        execution_mode="compat_fixed_slippage",
    )

    storage.save_empty(key)

    all_dates = ["2026-03-10", "2026-03-11", "2026-03-12"]
    missing = dates_missing_in_cache(
        storage=storage,
        dates=all_dates,
        symbol="BTCUSDT",
        code_hash="hash1",
        actor_plan_hash="plan1",
        execution_mode="compat_fixed_slippage",
    )

    assert missing == ["2026-03-11", "2026-03-12"]


def test_incremental_build_is_idempotent_on_rerun(tmp_path):
    storage = CacheStorage(tmp_path)
    all_dates = ["2026-03-10", "2026-03-11"]

    for day in all_dates:
        storage.save_empty(
            CacheKey(
                date=day,
                symbol="BTCUSDT",
                code_hash="hash1",
                actor_plan_hash="plan1",
                execution_mode="compat_fixed_slippage",
            )
        )

    missing = dates_missing_in_cache(
        storage=storage,
        dates=all_dates,
        symbol="BTCUSDT",
        code_hash="hash1",
        actor_plan_hash="plan1",
        execution_mode="compat_fixed_slippage",
    )

    assert missing == []


# ── B3 (cribado-r3-residual-seams) — dead-but-readable days ────────────────


def test_dates_missing_in_cache_treats_dead_day_as_missing(tmp_path):
    """A present, hash-valid, but DEAD (bars closed, every value empty/None)
    day must be treated as missing — widens the prior existence/corruption-
    only semantics so an incremental build rebuilds it instead of leaving a
    dead artifact silently cached forever."""
    storage = CacheStorage(tmp_path)
    dead_key = CacheKey(
        date="2026-03-10", symbol="BTCUSDT", code_hash="hash1",
        actor_plan_hash="plan1", execution_mode="compat_fixed_slippage",
    )
    storage.save(
        DayCache(
            key=dead_key,
            snapshots=[
                RegistrySnapshot(timestamp_ms=1000, values={}, metadata={}),
                RegistrySnapshot(timestamp_ms=2000, values={"vwap_daily": None}, metadata={}),
            ],
            total_ticks=5,
        )
    )

    missing = dates_missing_in_cache(
        storage=storage,
        dates=["2026-03-10"],
        symbol="BTCUSDT",
        code_hash="hash1",
        actor_plan_hash="plan1",
        execution_mode="compat_fixed_slippage",
    )

    assert missing == ["2026-03-10"], (
        "A dead-but-readable day must be counted as missing, got: " f"{missing}"
    )


def test_dates_missing_in_cache_legit_empty_day_not_missing(tmp_path):
    """False-trip safety guard (mirrors RONDA-2's WU13 precedent): a
    LEGITIMATELY empty day (zero snapshots — no 5m bar closed that day) must
    NOT be flagged as missing by the new dead-day fold — only a day with
    one-or-more snapshots that are all empty/None is dead."""
    storage = CacheStorage(tmp_path)
    empty_key = CacheKey(
        date="2026-03-11", symbol="BTCUSDT", code_hash="hash1",
        actor_plan_hash="plan1", execution_mode="compat_fixed_slippage",
    )
    storage.save_empty(empty_key)

    missing = dates_missing_in_cache(
        storage=storage,
        dates=["2026-03-11"],
        symbol="BTCUSDT",
        code_hash="hash1",
        actor_plan_hash="plan1",
        execution_mode="compat_fixed_slippage",
    )

    assert missing == [], (
        f"A legit zero-snapshot day must NOT be counted as missing, got: {missing}"
    )
