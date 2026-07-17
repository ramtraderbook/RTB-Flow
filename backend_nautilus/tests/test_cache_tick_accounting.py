"""WU4 (F4) — tick accounting must exclude failed days in BOTH cache builders.

Both builders incremented ``total_ticks`` immediately after reading a day's
aggTrades parquet, BEFORE checking whether that day's replay actually
succeeded (``if not outcome.ok: continue``). A day whose replay raised an
exception therefore still inflated ``total_ticks`` even though nothing was
cached for it — a reporting lie that makes a partially-failed build look
busier than it was.

The fix moves the tick accounting to AFTER the ``outcome.ok`` success check so
only successfully-replayed days contribute to ``total_ticks``.

These tests inject a FAKE ``replay_one_day`` that reports failure, while the
parquet for the day exists and is non-empty — proving the failed day's ticks
are not counted. Engine/actor plumbing is mocked out (no real Nautilus
replay), consistent with the existing report-honesty tests.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

from backend_nautilus.backtest.cache_build_core import ReplayDayOutcome


def _write_minimal_parquet(path: Path, *, rows: int = 5) -> None:
    """Write a small non-empty aggTrades parquet (rows > 1 so a failed day's
    tick count is unmistakably non-zero)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame({
        "timestamp": [1_710_028_800_000 + i for i in range(rows)],
        "price": [50000.0 + i for i in range(rows)],
        "qty": [0.01] * rows,
        "is_buyer_maker": [False] * rows,
    })
    df.to_parquet(path)


def test_facade_failed_day_does_not_inflate_total_ticks(tmp_path):
    """Facade ``build_nautilus_cache``: a day whose replay fails must NOT
    contribute its ticks to ``report.total_ticks``."""
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    symbol = "btcusdt"

    # Single requested day, parquet present and non-empty (5 ticks).
    _write_minimal_parquet(data_dir / symbol / "aggTrades" / "2026-03-01.parquet", rows=5)

    fake_engine = MagicMock()
    fake_snapper = MagicMock()
    fake_snapper.snapshots = []

    with (
        patch(
            "backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy",
            return_value=([], MagicMock()),
        ),
        patch("backend_nautilus.backtest.bar_snapshot_actor.BarSnapshotActor", return_value=fake_snapper),
        patch("nautilus_trader.backtest.engine.BacktestEngine", return_value=fake_engine),
        patch(
            "backend_nautilus.data.catalog_helpers.trade_ticks_from_df", return_value=[],
        ),
        patch(
            "backend_nautilus.data.catalog_helpers.bars_from_df", return_value=[],
        ),
        # Force the day's replay to FAIL.
        patch(
            "backend_nautilus.backtest.nautilus_cache.replay_one_day",
            return_value=ReplayDayOutcome(ok=False, ticks=0, error=RuntimeError("boom")),
        ),
    ):
        from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache

        report = build_nautilus_cache(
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

    assert report.days_failed == 1
    assert report.days_cached == 0
    assert report.total_ticks == 0, (
        f"Failed day must not contribute ticks; got total_ticks={report.total_ticks}"
    )


def test_facade_successful_day_counts_total_ticks(tmp_path):
    """Guard: a SUCCESSFUL day must still count its ticks (the fix must not
    drop accounting for good days)."""
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    symbol = "btcusdt"
    _write_minimal_parquet(data_dir / symbol / "aggTrades" / "2026-03-01.parquet", rows=7)

    fake_engine = MagicMock()
    fake_snapper = MagicMock()
    fake_snapper.snapshots = []

    with (
        patch(
            "backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy",
            return_value=([], MagicMock()),
        ),
        patch("backend_nautilus.backtest.bar_snapshot_actor.BarSnapshotActor", return_value=fake_snapper),
        patch("nautilus_trader.backtest.engine.BacktestEngine", return_value=fake_engine),
        patch(
            "backend_nautilus.data.catalog_helpers.trade_ticks_from_df", return_value=[],
        ),
        patch(
            "backend_nautilus.data.catalog_helpers.bars_from_df", return_value=[],
        ),
        patch(
            "backend_nautilus.backtest.nautilus_cache.replay_one_day",
            return_value=ReplayDayOutcome(ok=True, ticks=7),
        ),
    ):
        from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache

        report = build_nautilus_cache(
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

    assert report.days_cached == 1
    assert report.total_ticks == 7


def test_cli_counts_ticks_after_outcome_ok_check() -> None:
    """CLI ``_build_chunk``: the ``result.total_ticks += len(df)`` accounting
    must appear AFTER the ``if not outcome.ok: ... continue`` failure branch, so
    a failed day cannot inflate ticks.

    Invoking ``_build_chunk`` end-to-end requires a full args namespace plus the
    multiprocessing.Pool seam; this source-order assertion is the lightweight,
    unambiguous regression guard (mirrors the CLI source check used for WU1).
    """
    import inspect
    import importlib

    build_cache_nautilus = importlib.import_module("scripts.build_cache_nautilus")
    source = inspect.getsource(build_cache_nautilus._build_chunk)

    tick_pos = source.find("result.total_ticks += len(df)")
    outcome_check_pos = source.find("if not outcome.ok:")

    assert tick_pos != -1, "CLI must still account ticks via result.total_ticks += len(df)"
    assert outcome_check_pos != -1, "CLI must still gate on outcome.ok"
    assert tick_pos > outcome_check_pos, (
        "CLI tick accounting must come AFTER the outcome.ok failure check so a "
        "failed day does not inflate total_ticks (F4)."
    )


def test_warmup_day_success_still_counts_ticks(tmp_path):
    """A warmup day whose replay succeeds must still contribute ticks to
    total_ticks — F4 excludes only FAILED days, not warmup days."""
    import argparse
    import sys
    from pathlib import Path

    project_root = Path(__file__).resolve().parent.parent.parent
    nautilus_root = str(Path(__file__).resolve().parents[2])
    for p in [str(nautilus_root), str(project_root)]:
        if p not in sys.path:
            sys.path.insert(0, p)

    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    symbol = "btcusdt"

    _write_minimal_parquet(data_dir / symbol / "aggTrades" / "2026-03-10.parquet", rows=4)
    _write_minimal_parquet(data_dir / symbol / "aggTrades" / "2026-03-11.parquet", rows=6)

    fake_engine = MagicMock()
    fake_snapper = MagicMock()
    fake_snapper.snapshots = []

    args = argparse.Namespace(
        date_from="2026-03-11",
        date_to="2026-03-11",
        strategy=None,
        symbol=symbol,
        data_dir=str(data_dir),
        strategies_dir=str(project_root / "backend" / "signals" / "strategies"),
        cache_dir=str(cache_dir),
        chunk_days=30,
        warmup_days=1,
        imbalance_warmup_days=0,
        workers=1,
        verbose=False,
        dry_run=False,
        force=True,
    )
    chunk = [
        ("2026-03-10", 1_710_028_800_000),
        ("2026-03-11", 1_710_115_200_000),
    ]

    with (
        patch(
            "backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy",
            return_value=([], MagicMock()),
        ),
        patch("backend_nautilus.backtest.bar_snapshot_actor.BarSnapshotActor", return_value=fake_snapper),
        patch("nautilus_trader.backtest.engine.BacktestEngine", return_value=fake_engine),
        patch(
            "backend_nautilus.data.catalog_helpers.trade_ticks_from_df", return_value=[],
        ),
        patch(
            "backend_nautilus.data.catalog_helpers.bars_from_df", return_value=[],
        ),
        patch(
            "scripts.build_cache_nautilus.replay_one_day",
            side_effect=lambda **kwargs: ReplayDayOutcome(ok=True, ticks=len(kwargs["df"])),
        ),
    ):
        from scripts.build_cache_nautilus import _build_chunk

        result = _build_chunk(chunk, "2026-03-11", args)

    assert result.days_cached == 1
    assert result.total_ticks == 10, (
        "Warmup (4) + requested (6) successful replays must both count toward total_ticks; "
        f"got {result.total_ticks}"
    )
