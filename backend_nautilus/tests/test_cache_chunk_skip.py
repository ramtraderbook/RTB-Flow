"""WS-A.1 — Chunk-level skip guard: _build_chunk must early-return without
calling build_raw_actors_and_strategy when all save-days are already cached.

The guard MUST:
1. Use resolve_nautilus_cache_context() (the canonical resolver) — never hand-roll
   the key (ADR-1, design risk #3 mitigation).
2. Early-return (0, 0, 0.0) without calling build_raw_actors_and_strategy.
3. Compose correctly with --force: when force=True, build proceeds even if cached.
4. The sentinel exception planted on build_raw_actors_and_strategy is NEVER raised
   when all save-days are already cached (without force).

These tests FAIL before the fix because _build_chunk currently calls
build_raw_actors_and_strategy unconditionally at the top of the function.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure project root + nautilus root are on path (mirrors build_cache_nautilus.py)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [str(_NAUTILUS_ROOT), str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)


# ── helpers ───────────────────────────────────────────────────────────────────

def _make_args(cache_dir: str, force: bool = False, verbose: bool = False) -> argparse.Namespace:
    """Build an argparse.Namespace that mirrors what parse_args() produces."""
    return argparse.Namespace(
        date_from="2026-03-10",
        date_to="2026-03-10",
        strategy=None,
        symbol="btcusdt",
        data_dir=str(_PROJECT_ROOT / "data"),
        strategies_dir=str(_PROJECT_ROOT / "backend" / "signals" / "strategies"),
        cache_dir=cache_dir,
        chunk_days=30,
        warmup_days=14,
        imbalance_warmup_days=0,
        workers=1,
        verbose=verbose,
        dry_run=False,
        force=force,
    )


def _write_stub_cache_file(
    cache_dir: Path,
    date: str,
    *,
    warmup_days: int = 0,
    chunk_start_day: str | None = None,
) -> None:
    """Write a valid canonical cache file for the given date so storage.exists() returns True.

    WU3/FIX1 (JD round-1): the skip-guard predicate
    (``_day_cached_with_matching_warmup``) now also requires the stored
    artifact's ``warmup_days``/``chunk_start_day`` metadata to match the
    CURRENTLY REQUESTED chunk's values — exactly what a real build writes
    (``scripts/build_cache_nautilus.py`` ``_build_chunk``, the
    ``metadata={...}`` block passed to ``DayCache``). Defaults here
    (``warmup_days=0``, ``chunk_start_day=date``) mirror a single-day,
    no-warmup chunk — the scenario every caller in this file uses.
    """
    from backend_nautilus.backtest.cache import (
        CacheStorage,
        CacheKey,
        DayCache,
        RegistrySnapshot,
        resolve_nautilus_cache_context,
    )

    context = resolve_nautilus_cache_context(symbol="btcusdt", execution_mode="compat_fixed_slippage")
    key = CacheKey(
        date=date,
        symbol=context.symbol,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    snaps = [
        RegistrySnapshot(timestamp_ms=1_710_028_800_000 + i * 300_000, values={"x": float(i)})
        for i in range(3)
    ]
    day = DayCache(
        key=key,
        snapshots=snaps,
        total_ticks=1000,
        metadata={
            "warmup_days": warmup_days,
            "chunk_start_day": chunk_start_day if chunk_start_day is not None else date,
        },
    )
    storage = CacheStorage(cache_dir)
    storage.save(day)


# ── T-A1.1: skip when all save-days cached ────────────────────────────────────

def test_build_chunk_skips_engine_when_all_days_cached(tmp_path):
    """WS-A.1 T-A1.1 — When all save-days are already cached, _build_chunk must
    early-return (0, 0, 0.0) without calling build_raw_actors_and_strategy.

    The sentinel_error is planted on build_raw_actors_and_strategy so that if it
    IS called, the test fails with a clear message.
    """
    # Pre-populate the cache for 2026-03-10
    date = "2026-03-10"
    _write_stub_cache_file(tmp_path, date)

    args = _make_args(cache_dir=str(tmp_path), force=False)
    # Chunk: just the single day (no warmup in this unit test scenario)
    chunk = [(date, 1_710_028_800_000)]
    save_from_day = date

    sentinel_error = RuntimeError(
        "build_raw_actors_and_strategy was called even though all save-days are cached. "
        "The chunk-level skip guard is missing or broken (WS-A.1)."
    )

    with patch("backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy", side_effect=sentinel_error):
        # Import here so the patch is active during the call
        from scripts.build_cache_nautilus import _build_chunk
        result = _build_chunk(chunk, save_from_day, args)

    # Must return the skip tuple without raising
    assert result == (0, 0, 0.0), (
        f"Expected (0, 0, 0.0) for all-cached skip, got {result}"
    )


# ── T-A1.2: no skip when force=True ──────────────────────────────────────────

def test_build_chunk_does_not_skip_when_force_true(tmp_path):
    """WS-A.1 T-A1.2 — With --force, build_raw_actors_and_strategy must be called
    even though the cache already contains the day.
    """
    date = "2026-03-10"
    _write_stub_cache_file(tmp_path, date)

    args = _make_args(cache_dir=str(tmp_path), force=True)
    chunk = [(date, 1_710_028_800_000)]
    save_from_day = date

    was_called = []

    def fake_build(*a, **kw):
        was_called.append(True)
        raise RuntimeError("Aborting fake build after confirming entry point")

    with patch("backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy", side_effect=fake_build):
        from scripts.build_cache_nautilus import _build_chunk
        with pytest.raises(RuntimeError, match="Aborting fake build"):
            _build_chunk(chunk, save_from_day, args)

    assert was_called, (
        "build_raw_actors_and_strategy was NOT called with --force even though the day is cached. "
        "The chunk-level skip guard must not fire when force=True."
    )


# ── T-A1.3: partial cache — only some days cached ─────────────────────────────

def test_build_chunk_proceeds_when_some_days_not_cached(tmp_path):
    """WS-A.1 T-A1.3 — If even one save-day is missing from cache, the skip guard
    must NOT fire: build_raw_actors_and_strategy must be called.
    """
    date1 = "2026-03-10"
    date2 = "2026-03-11"
    # Cache only date1, NOT date2
    _write_stub_cache_file(tmp_path, date1)

    args = _make_args(cache_dir=str(tmp_path), force=False)
    chunk = [
        (date1, 1_710_028_800_000),
        (date2, 1_710_115_200_000),
    ]
    save_from_day = date1

    was_called = []

    def fake_build(*a, **kw):
        was_called.append(True)
        raise RuntimeError("Aborting after confirming build_raw_actors_and_strategy was called")

    with patch("backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy", side_effect=fake_build):
        from scripts.build_cache_nautilus import _build_chunk
        with pytest.raises(RuntimeError, match="Aborting"):
            _build_chunk(chunk, save_from_day, args)

    assert was_called, (
        "build_raw_actors_and_strategy was NOT called when only partial cache exists. "
        "Skip guard fired incorrectly."
    )
