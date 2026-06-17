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
    """CacheBuildReport must expose the four honesty fields the design calls for."""
    report = CacheBuildReport(
        days_requested=5,
        days_cached=3,
        days_skipped_missing_data=1,
        days_failed=1,
        errors=["2026-03-12: replay raised RuntimeError(...)"],
    )
    assert report.days_requested == 5
    assert report.days_cached == 3
    assert report.days_skipped_missing_data == 1
    assert report.days_failed == 1
    assert report.errors == ["2026-03-12: replay raised RuntimeError(...)"]
    assert not report.is_complete


def test_cache_build_report_is_complete_when_all_days_cached():
    report = CacheBuildReport(days_requested=3, days_cached=3, days_skipped_missing_data=0, days_failed=0)
    assert report.is_complete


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
