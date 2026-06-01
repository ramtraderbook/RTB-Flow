from __future__ import annotations

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, dates_missing_in_cache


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
