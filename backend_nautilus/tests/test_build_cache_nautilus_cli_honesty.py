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
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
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
        imbalance_warmup_days=0,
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
    # WU3/FIX1 (JD round-1): the skip-guard predicate also requires the
    # stored artifact's warmup_days/chunk_start_day metadata to match the
    # requested chunk's values (chunk=[(date, ts)], save_from_day=date →
    # chunk_warmup_count=0, chunk_start_day=date) — see
    # scripts/build_cache_nautilus.py `_build_chunk`'s metadata block.
    storage.save(
        DayCache(
            key=key,
            snapshots=snaps,
            total_ticks=10,
            metadata={"warmup_days": 0, "chunk_start_day": date},
        )
    )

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


# ── T6 (R4): missing parquet for an injected WARMUP day must NOT be counted ──

def test_build_chunk_excludes_warmup_day_from_missing_data_counter(tmp_path):
    """A chunk built with a warmup prefix (chunk_days includes days BEFORE
    save_from_day) must not count a missing-parquet WARMUP day against
    days_skipped_missing_data. Only days in save_dates (day >= save_from_day)
    are part of the "requested range" honesty contract — mirrors the
    is_warmup_day gate in backend_nautilus/backtest/nautilus_cache.py:403.

    Before the R4 fix, _build_chunk incremented days_skipped_missing_data /
    days_failed for EVERY day in chunk_days unconditionally, inflating the
    counters and falsely flagging is_partial=True / non-zero exit even when
    every REQUESTED day succeeded.
    """
    data_dir = tmp_path / "data"
    agg_dir = data_dir / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)

    # Only the REQUESTED day (2026-03-11) has a parquet file. The WARMUP day
    # (2026-03-10) has none — this must be excluded from the counters.
    import pandas as pd

    df = pd.DataFrame({
        "timestamp": [1_710_115_200_000],
        "price": [50000.0],
        "quantity": [0.01],
        "is_buyer_maker": [False],
    })
    df.to_parquet(agg_dir / "2026-03-11.parquet")

    cache_dir = tmp_path / "cache"
    args = _make_args(cache_dir=str(cache_dir), data_dir=str(data_dir), force=False)
    chunk = [
        ("2026-03-10", 1_710_028_800_000),  # warmup day — missing parquet, must NOT count
        ("2026-03-11", 1_710_115_200_000),  # requested day — has parquet, must succeed
    ]

    from scripts.build_cache_nautilus import _build_chunk

    result = _build_chunk(chunk, "2026-03-11", args)

    assert result.days_skipped_missing_data == 0, (
        "Missing parquet for a WARMUP day must not inflate days_skipped_missing_data "
        "— only requested (save_dates) days count toward the honesty contract."
    )
    assert result.days_failed == 0
    assert result.is_complete, (
        "A chunk where every REQUESTED day succeeded must report is_complete=True "
        "even when a warmup-only day's parquet is missing."
    )


def test_build_chunk_aborts_on_warmup_replay_exception(tmp_path):
    """A replay exception on an injected WARMUP day aborts the chunk.

    A mid-chunk replay exception leaves the shared per-chunk engine/actors with
    partially-updated accumulator state (replay_one_day's finally only clears the
    DATA QUEUE, not actor state). Continuing would cache the requested day on
    contaminated state — a silent fidelity break. So the chunk ABORTS:

      - days_failed stays 0 (the warmup day is not a REQUESTED day), but
      - the requested day is NOT cached (days_cached == 0),
      - is_complete is False, and
      - an abort note is recorded in errors.

    The requested day is rebuilt on the next idempotent run with a fresh engine.
    """
    import pandas as pd

    data_dir = tmp_path / "data"
    agg_dir = data_dir / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)

    df_warmup = pd.DataFrame({
        "timestamp": [1_710_028_800_000],
        "price": [50000.0],
        "quantity": [0.01],
        "is_buyer_maker": [False],
    })
    df_warmup.to_parquet(agg_dir / "2026-03-10.parquet")

    df_save = pd.DataFrame({
        "timestamp": [1_710_115_200_000],
        "price": [50000.0],
        "quantity": [0.01],
        "is_buyer_maker": [False],
    })
    df_save.to_parquet(agg_dir / "2026-03-11.parquet")

    cache_dir = tmp_path / "cache"
    args = _make_args(cache_dir=str(cache_dir), data_dir=str(data_dir), force=False)
    chunk = [
        ("2026-03-10", 1_710_028_800_000),  # warmup day
        ("2026-03-11", 1_710_115_200_000),  # requested day
    ]

    from scripts.build_cache_nautilus import _build_chunk
    from backend_nautilus.data.catalog_helpers import trade_ticks_from_df as _real_trade_ticks_from_df

    def _raise_only_for_warmup_day(df, instrument):
        if int(df["timestamp"].iloc[0]) == 1_710_028_800_000:
            raise RuntimeError("synthetic replay failure on warmup day")
        return _real_trade_ticks_from_df(df, instrument)

    with patch(
        "backend_nautilus.data.catalog_helpers.trade_ticks_from_df",
        side_effect=_raise_only_for_warmup_day,
    ):
        result = _build_chunk(chunk, "2026-03-11", args)

    assert result.days_failed == 0, (
        "A replay exception on a WARMUP day must not inflate days_failed — only "
        "requested (save_dates) days count toward the honesty contract."
    )
    # Contamination guard: the warmup failure aborts the chunk, so the requested
    # day is NOT cached and the build is reported incomplete with an abort note.
    assert result.days_cached == 0
    assert not result.is_complete
    assert any("abort" in e.lower() for e in result.errors), (
        f"Expected an abort note in errors, got: {result.errors}"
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


# ── T7: CLI main() writes cache_build_report.json with correct counters ───────

def test_main_writes_build_report_json_to_disk(tmp_path, monkeypatch):
    """Running the CLI over a range with a missing-parquet day must write
    cache_build_report.json to the cache dir, with:
    - schema_version == 1
    - counters.days_skipped_missing_parquet == 1 (one day requested, one missing)
    The file must be readable from disk (not just an in-memory side-effect) so it
    survives a process exit — that is the whole point of R2.
    """
    import json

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
        "--allow-partial",  # avoid sys.exit(1) so the assertion runs
    ]
    monkeypatch.setattr(sys, "argv", test_args)

    try:
        bcn.main()
    except SystemExit as exc:
        assert exc.code in (0, None), f"unexpected exit {exc.code}"

    report_path = cache_dir / "cache_build_report.json"
    assert report_path.exists(), (
        "cache_build_report.json must be written to cache_dir by CLI main() — "
        "this is the durable sidecar that R2 requires."
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["schema_version"] == 1, f"schema_version must be 1, got {report.get('schema_version')}"
    assert report["counters"]["days_skipped_missing_parquet"] == 1, (
        f"One day was requested with no parquet; days_skipped_missing_parquet must "
        f"be 1, got {report['counters'].get('days_skipped_missing_parquet')}"
    )


# ── T8: atomic write leaves no .tmp files in the cache dir ───────────────────

def test_build_report_atomic_write_no_tmp_files_remain(tmp_path, monkeypatch):
    """After main() completes, no .tmp_report_*.json file must remain in the
    cache dir — the atomic write must finish cleanly or clean up on failure.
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

    try:
        bcn.main()
    except SystemExit as exc:
        assert exc.code in (0, None)

    cache_dir_path = cache_dir
    if cache_dir_path.exists():
        tmp_files = list(cache_dir_path.glob(".tmp_report_*.json"))
        assert tmp_files == [], f"Stale .tmp report files remain after main(): {tmp_files}"


# ── T9: facade (build_nautilus_cache) must NOT write cache_build_report.json ─

def test_facade_does_not_write_build_report(tmp_path):
    """build_nautilus_cache() (the test-only facade in nautilus_cache.py) must
    NOT write cache_build_report.json — the sidecar is CLI-only per R2.
    Any filesystem side-effect here would break the 'NO filesystem writes in
    the test-only facade' invariant from the spec.
    """
    from unittest.mock import MagicMock, patch

    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    symbol = "btcusdt"
    # No parquet files — the facade will count days as missing without
    # touching the engine, which keeps the test lightweight.

    fake_engine = MagicMock()
    fake_engine.run.return_value = None
    fake_engine.end.return_value = None
    fake_snapper = MagicMock()
    fake_snapper.snapshots = []

    with (
        patch(
            "backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy",
            return_value=([], MagicMock()),
        ),
        patch("backend_nautilus.backtest.bar_snapshot_actor.BarSnapshotActor", return_value=fake_snapper),
        patch("nautilus_trader.backtest.engine.BacktestEngine", return_value=fake_engine),
    ):
        from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache

        build_nautilus_cache(
            date_from="2026-03-01",
            date_to="2026-03-01",
            symbol=symbol,
            data_dir=data_dir,
            cache_dir=cache_dir,
            chunk_days=2,
            warmup_days=0,
            force=True,
            verbose=False,
        )

    report_path = cache_dir / "cache_build_report.json"
    assert not report_path.exists(), (
        "build_nautilus_cache() (facade) must NOT write cache_build_report.json — "
        "this sidecar belongs to the CLI main() only (R2 spec invariant)."
    )
