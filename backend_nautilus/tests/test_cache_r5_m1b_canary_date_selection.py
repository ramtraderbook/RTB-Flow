"""JD-A-R5/JD-B-R5 (WARNING) — the M1b post-build parity canary must target
a day that ACTUALLY has a cache artifact, not just the last REQUESTED day
(``days[-1]``). With ``--allow-partial`` and the last requested day missing
(skipped or failed during the build), ``days[-1]`` is unbuilt — the canary
would run against a day with no cache artifact, producing a confusing
cache-miss failure instead of a real parity signal.

On an all-cached idempotent re-run (nothing new cached this run because
everything was already built by a prior run) verification must NOT be
silently skipped either — a pre-existing cached day is still verifiable.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot
from scripts.build_cache_nautilus import _select_canary_date


class _FakeContext:
    symbol = "BTCUSDT"
    code_hash = "codehash"
    actor_plan_hash = "planhash"
    execution_mode = "compat_fixed_slippage"
    engine_order_hash = "orderhash"


def _write_fake_cache_file(
    cache_dir: Path, date: str, ctx: _FakeContext, *, alive: bool = True
) -> None:
    """Write a REAL, readable cache artifact via ``CacheStorage.save`` —
    G4 (cribado-r2-sibling-paths) added a readability + aliveness check to
    ``_select_canary_date``, so a garbage-bytes-only fixture (pre-G4) would
    now always be rejected as corrupt. ``alive=False`` writes a dead-but-
    readable artifact (bars closed, every published value empty) for the G4
    aliveness-skip regression test.
    """
    storage = CacheStorage(cache_dir)
    key = CacheKey.from_context(ctx, date=date)
    values = {"vwap_daily": 95000.0} if alive else {}
    storage.save(
        DayCache(
            key=key,
            snapshots=[RegistrySnapshot(timestamp_ms=1000, values=values, metadata={})],
            total_ticks=10,
        )
    )


def _write_corrupt_cache_file(cache_dir: Path, date: str, ctx: _FakeContext) -> None:
    key = CacheKey.from_context(ctx, date=date)
    path = cache_dir / key.file_name()
    path.write_bytes(b"not a real gzip pickle, corrupt fixture")


class TestSelectCanaryDate:
    def test_targets_last_cached_day_when_last_requested_day_missing(self, tmp_path):
        ctx = _FakeContext()
        # 3 requested days, only the first 2 actually cached (3rd missing —
        # e.g. --allow-partial with the last day's parquet absent).
        _write_fake_cache_file(tmp_path, "2026-03-08", ctx)
        _write_fake_cache_file(tmp_path, "2026-03-09", ctx)

        days = [("2026-03-08", 0), ("2026-03-09", 0), ("2026-03-10", 0)]
        result = _select_canary_date(days, str(tmp_path), ctx)

        assert result == "2026-03-09", (
            "must target the last CACHED day (2026-03-09), not the last "
            "REQUESTED day (2026-03-10), which has no artifact"
        )

    def test_targets_pre_existing_cached_day_on_idempotent_all_cached_rerun(self, tmp_path):
        ctx = _FakeContext()
        # Simulates a re-run where every requested day was already cached by
        # a prior run (this run's total_cached tally would be 0, but the
        # days ARE verifiable).
        _write_fake_cache_file(tmp_path, "2026-03-08", ctx)
        _write_fake_cache_file(tmp_path, "2026-03-09", ctx)

        days = [("2026-03-08", 0), ("2026-03-09", 0)]
        result = _select_canary_date(days, str(tmp_path), ctx)

        assert result == "2026-03-09"

    def test_returns_none_when_no_requested_day_is_cached(self, tmp_path):
        ctx = _FakeContext()
        days = [("2026-03-08", 0), ("2026-03-09", 0)]
        result = _select_canary_date(days, str(tmp_path), ctx)

        assert result is None

    def test_skips_over_missing_days_to_find_an_earlier_cached_one(self, tmp_path):
        ctx = _FakeContext()
        # Last TWO requested days missing; only the first is cached.
        _write_fake_cache_file(tmp_path, "2026-03-08", ctx)

        days = [("2026-03-08", 0), ("2026-03-09", 0), ("2026-03-10", 0)]
        result = _select_canary_date(days, str(tmp_path), ctx)

        assert result == "2026-03-08"

    # ── G4 (cribado-r2-sibling-paths, WU5): skip corrupt/dead days ─────────

    def test_skips_corrupt_day_to_find_an_earlier_readable_one(self, tmp_path):
        ctx = _FakeContext()
        _write_fake_cache_file(tmp_path, "2026-03-08", ctx)
        _write_corrupt_cache_file(tmp_path, "2026-03-09", ctx)

        days = [("2026-03-08", 0), ("2026-03-09", 0)]
        result = _select_canary_date(days, str(tmp_path), ctx)

        assert result == "2026-03-08", (
            "the last day (2026-03-09) is a corrupt artifact — must fall back "
            "to the earlier readable day, not select the corrupt one"
        )

    def test_skips_dead_day_to_find_an_earlier_alive_one(self, tmp_path):
        """A dead-but-readable last day (bars closed but every published
        value empty/None) must be skipped — selecting it as the canary
        target would only ever produce a vacuous (empty-vs-empty) parity
        comparison, never a real fidelity signal."""
        ctx = _FakeContext()
        _write_fake_cache_file(tmp_path, "2026-03-08", ctx, alive=True)
        _write_fake_cache_file(tmp_path, "2026-03-09", ctx, alive=False)

        days = [("2026-03-08", 0), ("2026-03-09", 0)]
        result = _select_canary_date(days, str(tmp_path), ctx)

        assert result == "2026-03-08"

    def test_returns_none_when_only_day_is_corrupt(self, tmp_path):
        ctx = _FakeContext()
        _write_corrupt_cache_file(tmp_path, "2026-03-08", ctx)

        days = [("2026-03-08", 0)]
        result = _select_canary_date(days, str(tmp_path), ctx)

        assert result is None

    def test_returns_none_when_only_day_is_dead(self, tmp_path):
        ctx = _FakeContext()
        _write_fake_cache_file(tmp_path, "2026-03-08", ctx, alive=False)

        days = [("2026-03-08", 0)]
        result = _select_canary_date(days, str(tmp_path), ctx)

        assert result is None
