"""PR2/B — honest build reporting for build_nautilus_cache().

Before the fix, build_nautilus_cache() silently swallowed two failure
classes:
  - a missing aggTrades parquet for a requested day (bare ``continue``)
  - any exception raised during a day's replay (bare ``except Exception:
    continue``)

Both cases made a partial build look identical to a complete one: the
function returned ``(total_cached, total_ticks, elapsed)`` with no signal
that some requested days were skipped or failed. This test exercises the
day-loop directly against a stubbed environment (no real Nautilus engine)
to assert that skipped/failed days are tracked and reported, without
requiring the full nautilus_trader stack or real market data.
"""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from backend_nautilus.backtest.nautilus_cache import CacheBuildReport, _scan_chunk_days


class _FakeStorage:
    """Minimal stand-in for CacheStorage — always reports MISS."""

    def exists(self, key) -> bool:
        return False

    def save(self, day_cache) -> None:
        pass


def test_cache_build_report_dataclass_shape():
    """CacheBuildReport must expose the four honesty fields the spec requires,
    using the exact field names from cache-resilience/spec.md.
    """
    report = CacheBuildReport(
        days_attempted=5,
        days_cached=3,
        days_skipped_missing_parquet=1,
        days_failed=1,
        errors=["2026-03-12: replay raised RuntimeError(...)"],
    )
    assert report.days_attempted == 5
    assert report.days_cached == 3
    assert report.days_skipped_missing_parquet == 1
    assert report.days_failed == 1
    assert report.errors == ["2026-03-12: replay raised RuntimeError(...)"]
    assert not report.is_complete


def test_cache_build_report_is_complete_when_all_days_cached():
    report = CacheBuildReport(days_attempted=3, days_cached=3, days_skipped_missing_parquet=0, days_failed=0)
    assert report.is_complete


def test_cache_build_report_unpacks_as_legacy_3_tuple():
    """A caller doing `cached, ticks, elapsed = build_nautilus_cache(...)` must
    keep working — CacheBuildReport is the function's DEFAULT return value
    now (no opt-in kwarg), so it must remain tuple-unpackable.
    """
    report = CacheBuildReport(
        days_attempted=2,
        days_cached=2,
        days_skipped_missing_parquet=0,
        days_failed=0,
        total_ticks=12345,
        elapsed_seconds=1.5,
    )
    cached, ticks, elapsed = report
    assert (cached, ticks, elapsed) == (2, 12345, 1.5)
    assert len(report) == 3
    assert report[0] == 2 and report[1] == 12345 and report[2] == 1.5
    assert report == (2, 12345, 1.5)


def test_scan_chunk_days_reports_missing_parquet(tmp_path):
    """A day with no parquet file must be counted as skipped, not silently dropped."""
    data_dir = tmp_path / "data"
    symbol = "btcusdt"
    agg_dir = data_dir / symbol / "aggTrades"
    agg_dir.mkdir(parents=True)

    # Day 1 has data, day 2 does not.
    (agg_dir / "2026-03-10.parquet").write_bytes(b"")  # presence check only; not parsed here

    chunk = [("2026-03-10", 0), ("2026-03-11", 0)]
    found, missing = _scan_chunk_days(chunk, data_dir=data_dir, symbol=symbol)

    assert found == [("2026-03-10", 0)]
    assert missing == [("2026-03-11", 0)]


def test_scan_chunk_days_all_present(tmp_path):
    data_dir = tmp_path / "data"
    symbol = "btcusdt"
    agg_dir = data_dir / symbol / "aggTrades"
    agg_dir.mkdir(parents=True)
    (agg_dir / "2026-03-10.parquet").write_bytes(b"")
    (agg_dir / "2026-03-11.parquet").write_bytes(b"")

    chunk = [("2026-03-10", 0), ("2026-03-11", 0)]
    found, missing = _scan_chunk_days(chunk, data_dir=data_dir, symbol=symbol)

    assert found == chunk
    assert missing == []


def test_missing_parquet_logged_at_warning(tmp_path, caplog):
    """Missing-parquet days must be logged at WARNING, not silently skipped."""
    data_dir = tmp_path / "data"
    symbol = "btcusdt"
    agg_dir = data_dir / symbol / "aggTrades"
    agg_dir.mkdir(parents=True)
    (agg_dir / "2026-03-10.parquet").write_bytes(b"")

    chunk = [("2026-03-10", 0), ("2026-03-11", 0)]
    with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.nautilus_cache"):
        _scan_chunk_days(chunk, data_dir=data_dir, symbol=symbol, log_missing=True)

    assert any("2026-03-11" in record.message for record in caplog.records), (
        "Missing parquet for 2026-03-11 must be logged at WARNING level, not swallowed silently."
    )


# ── CRITICAL 2 — warmup-day accounting must not inflate report counters ──────

def _write_minimal_parquet(path: Path) -> None:
    import pandas as pd

    path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame({
        "timestamp": [1_710_028_800_000],
        "price": [50000.0],
        "qty": [0.01],
        "is_buyer_maker": [False],
    })
    df.to_parquet(path)


def test_build_nautilus_cache_excludes_warmup_days_from_report_counters(tmp_path):
    """Multi-chunk run: chunk 2 injects `warmup_days` days BEFORE the requested
    range to seed cross-day indicator continuity. A missing-parquet day inside
    the injected warmup window must NOT be counted in
    `days_attempted`/`days_skipped_missing_parquet`/`days_failed` — only days
    inside the user-requested [date_from, date_to] range count, per
    cache-resilience/spec.md: days_attempted == days_cached +
    days_skipped_missing_parquet + days_failed.

    Engine/actor plumbing is mocked out (no real Nautilus replay) so this
    exercises only the day-loop's counting/boundary logic.
    """
    from unittest.mock import MagicMock, patch

    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    symbol = "btcusdt"

    # Requested range: 2026-03-01..2026-03-04 (4 days), chunk_days=2, warmup_days=1
    # -> chunk 1 = [03-01, 03-02] (no warmup injected, i == 0)
    # -> chunk 2 = [warmup=02-28, 03-03, 03-04] (save_start=1)
    # Write parquet for every REQUESTED day except 03-03 (missing, requested).
    # Deliberately do NOT write parquet for the injected warmup day 02-28
    # (missing, but it's a warmup day — must not be counted).
    for day in ["2026-03-01", "2026-03-02", "2026-03-04"]:
        _write_minimal_parquet(data_dir / symbol / "aggTrades" / f"{day}.parquet")
    # 2026-03-03 (requested) and 2026-02-28 (warmup) intentionally absent.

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
        patch(
            "backend_nautilus.data.catalog_helpers.trade_ticks_from_df",
            return_value=[],
        ),
        patch(
            "backend_nautilus.data.catalog_helpers.bars_from_df",
            return_value=[],
        ),
    ):
        from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache

        report = build_nautilus_cache(
            date_from="2026-03-01",
            date_to="2026-03-04",
            symbol=symbol,
            data_dir=data_dir,
            cache_dir=cache_dir,
            chunk_days=2,
            warmup_days=1,
            force=True,
            verbose=False,
        )

    # 4 requested days. 03-03 is missing parquet -> 1 skip. The other 3
    # (01, 02, 04) replay successfully via the mocked engine -> 3 cached.
    assert report.days_attempted == 4, f"days_attempted must equal requested days only, got {report.days_attempted}"
    assert report.days_skipped_missing_parquet == 1, (
        f"Only the REQUESTED missing day (03-03) must count, not the warmup-day "
        f"miss (02-28); got {report.days_skipped_missing_parquet}"
    )
    assert report.days_failed == 0
    assert report.days_cached == 3
    # The core invariant from cache-resilience/spec.md Scenario "A partial
    # build is never reported as complete":
    assert report.days_attempted == (
        report.days_cached + report.days_skipped_missing_parquet + report.days_failed
    )


def test_build_nautilus_cache_returns_honest_report_by_default(tmp_path):
    """A DIRECT caller of build_nautilus_cache() (no opt-in kwarg) must receive
    honest counts — CRITICAL 1: the function itself must not rely on an
    external coverage gate to surface partial-build state.
    """
    from unittest.mock import MagicMock, patch

    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    symbol = "btcusdt"
    # No parquet written at all -> every requested day is missing.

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
    ):
        from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache

        result = build_nautilus_cache(
            date_from="2026-03-01",
            date_to="2026-03-02",
            symbol=symbol,
            data_dir=data_dir,
            cache_dir=cache_dir,
            chunk_days=2,
            warmup_days=0,
            force=True,
            verbose=False,
        )

    # Legacy tuple-unpack still works...
    cached, ticks, elapsed = result
    assert cached == 0
    # ...AND the honest counters are visible WITHOUT any report= kwarg.
    assert result.days_attempted == 2
    assert result.days_skipped_missing_parquet == 2
    assert not result.is_complete, "A fully-missing build must never report is_complete=True"


def test_build_nautilus_cache_uses_shared_core_chunk_warmup_functions(tmp_path):
    """PR1 (design D1) — build_nautilus_cache() must delegate date enumeration
    and chunk/warmup splitting to the shared
    backend_nautilus.backtest.cache_build_core functions (the same ones the
    CLI re-exports as ``_parse_dates``/``_chunk_days``), not a private inline
    helper. This pins the facade to the CORE module so both builders cannot
    silently drift apart again.
    """
    from unittest.mock import MagicMock, patch

    import backend_nautilus.backtest.cache_build_core as core

    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    symbol = "btcusdt"

    for day in ["2026-03-01", "2026-03-02", "2026-03-03", "2026-03-04"]:
        _write_minimal_parquet(data_dir / symbol / "aggTrades" / f"{day}.parquet")

    fake_engine = MagicMock()
    fake_engine.run.return_value = None
    fake_engine.end.return_value = None
    fake_snapper = MagicMock()
    fake_snapper.snapshots = []

    real_enumerate_days = core.enumerate_days
    real_chunk_with_warmup = core.chunk_with_warmup

    with (
        patch(
            "backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy",
            return_value=([], MagicMock()),
        ),
        patch("backend_nautilus.backtest.bar_snapshot_actor.BarSnapshotActor", return_value=fake_snapper),
        patch("nautilus_trader.backtest.engine.BacktestEngine", return_value=fake_engine),
        patch(
            "backend_nautilus.data.catalog_helpers.trade_ticks_from_df",
            return_value=[],
        ),
        patch(
            "backend_nautilus.data.catalog_helpers.bars_from_df",
            return_value=[],
        ),
        patch(
            "backend_nautilus.backtest.nautilus_cache.enumerate_days",
            side_effect=real_enumerate_days,
        ) as spy_enumerate,
        patch(
            "backend_nautilus.backtest.nautilus_cache.chunk_with_warmup",
            side_effect=real_chunk_with_warmup,
        ) as spy_chunk,
    ):
        from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache

        report = build_nautilus_cache(
            date_from="2026-03-01",
            date_to="2026-03-04",
            symbol=symbol,
            data_dir=data_dir,
            cache_dir=cache_dir,
            chunk_days=2,
            warmup_days=1,
            force=True,
            verbose=False,
        )

    spy_enumerate.assert_called_once_with("2026-03-01", "2026-03-04")
    spy_chunk.assert_called_once_with(
        real_enumerate_days("2026-03-01", "2026-03-04"),
        2,
        1,
        return_warmup_counts=True,
    )
    # Byte-identical chunk/warmup output through the facade path (no
    # behavior change from the extraction) — chunk 1 has no warmup (i == 0),
    # chunk 2 injects exactly 1 warmup day.
    assert report.days_attempted == 4
    assert report.days_cached == 4
    assert report.is_complete
