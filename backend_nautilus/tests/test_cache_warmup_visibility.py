"""D-warmup (visibility): surface warmup_days in the screening cache_stats.

Instead of hard-rejecting under-warmed caches on read (which would break the
many tests that build fast warmup_days=0 fixtures), the screening result makes
the cache's warmup explicit so an operator can SEE what warmup a result was
screened on. A mixed set like [5, 14] exposes an under-warmed day in the range.
"""
from types import SimpleNamespace

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    _cache_stats,
    _warmup_days_seen,
)


def _fake_day(warmup):
    meta = {} if warmup is None else {"warmup_days": warmup}
    return SimpleNamespace(metadata=meta)


def test_warmup_days_seen_returns_sorted_distinct():
    days = [_fake_day(14), _fake_day(14), _fake_day(5)]
    assert _warmup_days_seen(days) == [5, 14]


def test_warmup_days_seen_ignores_absent_field():
    days = [_fake_day(None), _fake_day(14), _fake_day(None)]
    assert _warmup_days_seen(days) == [14]


def test_warmup_days_seen_empty_for_no_recorded_warmup():
    assert _warmup_days_seen([_fake_day(None)]) == []


def test_cache_stats_includes_warmup_days():
    stats = _cache_stats(
        cache_dir="/tmp/cache",
        requested_dates=["2026-03-10"],
        validated_dates=["2026-03-10"],
        code_hash="abc",
        actor_plan_hash="def",
        execution_mode="compat_fixed_slippage",
        cache_warmup_days=[14],
    )
    assert stats["warmup_days"] == [14]


def test_cache_stats_warmup_days_defaults_to_empty_list():
    stats = _cache_stats(
        cache_dir="/tmp/cache",
        requested_dates=["2026-03-10"],
        validated_dates=["2026-03-10"],
        code_hash="abc",
        actor_plan_hash="def",
        execution_mode="compat_fixed_slippage",
    )
    assert stats["warmup_days"] == []
