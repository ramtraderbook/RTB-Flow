"""PR2.5 — CLI honesty for scripts/build_cache_nautilus.py (Item B, CLI gap).

build_nautilus_cache() (backend_nautilus/backtest/nautilus_cache.py) was made
honest in PR2 via the optional CacheBuildReport kwarg. scripts/build_cache_nautilus.py
is a *separate* implementation (its own ``_build_chunk``) used by the operator-facing
CLI and by scripts/build_cache_range_driver.py as a subprocess. It still silently
``continue``d past missing-parquet days and per-day replay exceptions without
counting or logging them, so a partial build was indistinguishable from a complete
one from the CLI's own exit code.

These tests exercise ``_build_chunk``'s day-counting logic directly (mocking the
engine/actor plumbing exactly like test_cache_chunk_skip.py does) and the new
``main()``-level exit-code/summary honesty.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
for _p in [str(_NAUTILUS_ROOT), str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _make_args(cache_dir: str, data_dir: str, force: bool = False, verbose: bool = False) -> argparse.Namespace:
    return argparse.Namespace(
        date_from="2026-03-10",
        date_to="2026-03-11",
        strategy=None,
        symbol="btcusdt",
        data_dir=data_dir,
        strategies_dir=str(_PROJECT_ROOT / "backend" / "signals" / "strategies"),
        cache_dir=cache_dir,
        chunk_days=30,
        warmup_days=0,
        workers=1,
        verbose=verbose,
        dry_run=False,
        force=force,
    )


# ── T1: missing parquet day is counted, not silently skipped ─────────────────

def test_build_chunk_counts_missing_parquet_days(tmp_path):
    """A day with no aggTrades parquet file must increment days_skipped_missing_data
    on the returned BuildChunkResult, not just vanish from the totals.
    """
    data_dir = tmp_path / "data"
    (data_dir / "btcusdt" / "aggTrades").mkdir(parents=True)
    # No parquet files written at all — both days in the chunk are "missing".

    cache_dir = tmp_path / "cache"
    args = _make_args(cache_dir=str(cache_dir), data_dir=str(data_dir), force=False)
    chunk = [
        ("2026-03-10", 1_710_028_800_000),
        ("2026-03-11", 1_710_115_200_000),
    ]

    from scripts.build_cache_nautilus import _build_chunk

    result = _build_chunk(chunk, "2026-03-10", args)

    # Backward-compatible 3-tuple unpack must still work (callers: parallel worker)
    days_cached, total_ticks, elapsed = result[:3]
    assert days_cached == 0
    assert total_ticks == 0

    # New honesty fields must be present (either as a 4th element or named attrs)
    assert hasattr(result, "days_skipped_missing_data") or len(result) >= 4, (
        "_build_chunk must report missing-parquet days, not just silently return "
        "(0, 0, 0.0) which is indistinguishable from 'genuinely nothing to do'."
    )


# ── T2: per-day replay exception is counted, not silently skipped ────────────

def test_build_chunk_counts_failed_days_on_replay_exception(tmp_path):
    """A day whose tick/bar conversion or engine.run() raises must increment
    days_failed, not just ``continue`` past it.
    """
    import pandas as pd

    data_dir = tmp_path / "data"
    agg_dir = data_dir / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    # Write a minimal-but-present parquet so the missing-parquet branch isn't hit.
    df = pd.DataFrame({
        "timestamp": [1_710_028_800_000],
        "price": [50000.0],
        "qty": [0.01],
        "is_buyer_maker": [False],
    })
    df.to_parquet(agg_dir / "2026-03-10.parquet")

    cache_dir = tmp_path / "cache"
    args = _make_args(cache_dir=str(cache_dir), data_dir=str(data_dir), force=False)
    chunk = [("2026-03-10", 1_710_028_800_000)]

    from scripts.build_cache_nautilus import _build_chunk

    with patch(
        "backend_nautilus.backtest.bar_snapshot_actor.BarSnapshotActor.clear",
        side_effect=RuntimeError("synthetic replay failure"),
    ):
        result = _build_chunk(chunk, "2026-03-10", args)

    days_cached = result[0]
    assert days_cached == 0
    assert hasattr(result, "days_failed") or len(result) >= 4, (
        "_build_chunk must report per-day replay exceptions as failures, not "
        "swallow them via bare except/continue."
    )


# ── T3: a fully successful build still returns a clean/complete result ───────

def test_build_chunk_clean_result_has_no_skips_or_failures(tmp_path):
    """Sanity check: when _build_chunk early-returns via the existing all-cached
    skip guard, the honesty counters must read zero skips/failures (it is a
    legitimate no-op, not a gap).
    """
    from backend_nautilus.backtest.cache import (
        CacheStorage,
        CacheKey,
        DayCache,
        RegistrySnapshot,
        resolve_nautilus_cache_context,
    )

    date = "2026-03-10"
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    (data_dir / "btcusdt" / "aggTrades").mkdir(parents=True)

    context = resolve_nautilus_cache_context(symbol="btcusdt", execution_mode="compat_fixed_slippage")
    key = CacheKey(
        date=date,
        symbol=context.symbol,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    snaps = [RegistrySnapshot(timestamp_ms=1_710_028_800_000, values={"x": 1.0})]
    storage = CacheStorage(cache_dir)
    storage.save(DayCache(key=key, snapshots=snaps, total_ticks=10))

    args = _make_args(cache_dir=str(cache_dir), data_dir=str(data_dir), force=False)
    chunk = [(date, 1_710_028_800_000)]

    from scripts.build_cache_nautilus import _build_chunk

    sentinel = RuntimeError("must not be called — skip guard should fire")
    with patch("backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy", side_effect=sentinel):
        result = _build_chunk(chunk, date, args)

    assert result[0] == 0  # nothing newly cached (already cached)
    if hasattr(result, "days_skipped_missing_data"):
        assert result.days_skipped_missing_data == 0
        assert result.days_failed == 0


# ── T4: CLI main() exits non-zero on a partial build (missing parquet) ───────

def test_main_exits_nonzero_when_days_skipped_missing_parquet(tmp_path, monkeypatch, capsys):
    """End-to-end: running the CLI over a range where every day's parquet is
    missing must exit non-zero, not silently report exit 0 / "Done."
    """
    data_dir = tmp_path / "data"
    (data_dir / "btcusdt" / "aggTrades").mkdir(parents=True)
    cache_dir = tmp_path / "cache"

    import scripts.build_cache_nautilus as bcn

    test_args = [
        "build_cache_nautilus.py",
        "--from", "2026-03-10",
        "--to", "2026-03-10",
        "--data-dir", str(data_dir),
        "--cache-dir", str(cache_dir),
        "--workers", "1",
    ]
    monkeypatch.setattr(sys, "argv", test_args)

    with pytest.raises(SystemExit) as exc_info:
        bcn.main()

    assert exc_info.value.code != 0, (
        "main() must exit non-zero when days were skipped due to missing parquet "
        "data — a 0 exit code on a partial build is the honesty gap this PR closes."
    )


# ── T5: CLI main() with --allow-partial opts into exit 0 despite skips ───────

def test_main_allow_partial_flag_exits_zero_despite_skips(tmp_path, monkeypatch):
    """--allow-partial is the explicit opt-in for an operator who knows some days
    have no data yet and wants exit 0 anyway (e.g. live-trailing builds).
    """
    data_dir = tmp_path / "data"
    (data_dir / "btcusdt" / "aggTrades").mkdir(parents=True)
    cache_dir = tmp_path / "cache"

    import scripts.build_cache_nautilus as bcn

    test_args = [
        "build_cache_nautilus.py",
        "--from", "2026-03-10",
        "--to", "2026-03-10",
        "--data-dir", str(data_dir),
        "--cache-dir", str(cache_dir),
        "--workers", "1",
        "--allow-partial",
    ]
    monkeypatch.setattr(sys, "argv", test_args)

    # main() should either return normally (implicit exit 0) or raise SystemExit(0).
    try:
        bcn.main()
    except SystemExit as exc:
        assert exc.code in (0, None)
