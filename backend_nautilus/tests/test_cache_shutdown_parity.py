"""WU2 (F2) — engine shutdown parity across both cache builders.

Before this fix the two builders diverged on engine shutdown:
  - the facade ``build_nautilus_cache`` called ``engine.end()`` but swallowed any
    failure in a bare ``except`` (only a warning; ``is_complete`` stayed True);
  - the CLI ``_build_chunk`` never called ``engine.end()`` at ALL.

The fix introduces a shared ``finalize_engine`` seam in ``cache_build_core.py``,
wraps each builder's day loop in try/finally so shutdown ALWAYS runs, and routes
``engine.end()`` failures into the report's ``errors`` channel so ``is_complete``
reflects shutdown health.

These tests exercise the shared seam directly plus the facade end-to-end via the
existing FAKE-engine mock pattern.
"""
from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from backend_nautilus.backtest.cache_build_core import finalize_engine


def _write_minimal_parquet(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({
        "timestamp": [1_710_028_800_000],
        "price": [50000.0],
        "qty": [0.01],
        "is_buyer_maker": [False],
    }).to_parquet(path)


# ── shared seam ────────────────────────────────────────────────────────────────

class TestFinalizeEngineSeam:
    def test_calls_engine_end(self) -> None:
        engine = MagicMock()
        finalize_engine(engine)
        engine.end.assert_called_once()

    def test_routes_failure_to_on_error_sink(self) -> None:
        engine = MagicMock()
        engine.end.side_effect = RuntimeError("shutdown boom")
        seen: list[Exception] = []
        finalize_engine(engine, on_error=seen.append)
        assert len(seen) == 1 and isinstance(seen[0], RuntimeError)

    def test_reraises_when_no_sink(self) -> None:
        engine = MagicMock()
        engine.end.side_effect = RuntimeError("shutdown boom")
        with pytest.raises(RuntimeError, match="shutdown boom"):
            finalize_engine(engine)


# ── is_complete reflects shutdown health ─────────────────────────────────────────

class TestReportIsCompleteFactorsErrors:
    def test_facade_report_incomplete_when_errors_present(self) -> None:
        from backend_nautilus.backtest.nautilus_cache import CacheBuildReport

        report = CacheBuildReport(days_attempted=1, days_cached=1)
        assert report.is_complete is True
        report.errors.append("engine.end(): RuntimeError(boom)")
        assert report.is_complete is False, (
            "A shutdown failure recorded in errors must make is_complete False"
        )

    def test_cli_result_incomplete_when_errors_present(self) -> None:
        import importlib

        mod = importlib.import_module("scripts.build_cache_nautilus")
        result = mod.BuildChunkResult(days_cached=1)
        assert result.is_complete is True
        result.errors.append("engine.end(): RuntimeError(boom)")
        assert result.is_complete is False


# ── facade end-to-end: shutdown always called, failure surfaced ──────────────────

class TestFacadeShutdownEndToEnd:
    def _run(self, tmp_path, *, end_side_effect=None, replay_outcome=None):
        data_dir = tmp_path / "data"
        cache_dir = tmp_path / "cache"
        symbol = "btcusdt"
        _write_minimal_parquet(data_dir / symbol / "aggTrades" / "2026-03-01.parquet")

        fake_engine = MagicMock()
        if end_side_effect is not None:
            fake_engine.end.side_effect = end_side_effect
        fake_snapper = MagicMock()
        fake_snapper.snapshots = []

        patches = [
            patch(
                "backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy",
                return_value=([], MagicMock()),
            ),
            patch("backend_nautilus.backtest.bar_snapshot_actor.BarSnapshotActor", return_value=fake_snapper),
            patch("nautilus_trader.backtest.engine.BacktestEngine", return_value=fake_engine),
            patch("backend_nautilus.data.catalog_helpers.trade_ticks_from_df", return_value=[]),
            patch("backend_nautilus.data.catalog_helpers.bars_from_df", return_value=[]),
        ]
        if replay_outcome is not None:
            patches.append(
                patch(
                    "backend_nautilus.backtest.nautilus_cache.replay_one_day",
                    return_value=replay_outcome,
                )
            )

        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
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
        return report, fake_engine

    def test_facade_always_calls_engine_end(self, tmp_path) -> None:
        report, fake_engine = self._run(tmp_path)
        fake_engine.end.assert_called_once()
        assert report.is_complete is True

    def test_facade_records_shutdown_failure_in_errors(self, tmp_path) -> None:
        report, fake_engine = self._run(tmp_path, end_side_effect=RuntimeError("shutdown boom"))
        fake_engine.end.assert_called_once()
        assert any("engine.end()" in e for e in report.errors), (
            f"engine.end() failure must be recorded in report.errors; got {report.errors}"
        )
        assert report.is_complete is False, (
            "A swallowed-then-recorded shutdown failure must flip is_complete to False"
        )

    def test_facade_calls_engine_end_even_on_early_replay_error(self, tmp_path) -> None:
        """An exception mid-chunk must not skip the finally-block shutdown."""
        from backend_nautilus.backtest.cache_build_core import ReplayDayOutcome

        report, fake_engine = self._run(
            tmp_path,
            replay_outcome=ReplayDayOutcome(ok=False, ticks=3, error=RuntimeError("boom")),
        )
        fake_engine.end.assert_called_once()
        assert report.days_failed == 1


# ── CLI end-to-end: shutdown always called, failure surfaced ───────────────────

class TestCliShutdownEndToEnd:
    def _run_cli(self, tmp_path, *, end_side_effect=None, replay_raises: bool = False):
        import argparse
        import sys
        from pathlib import Path

        import pandas as pd

        project_root = Path(__file__).resolve().parent.parent.parent
        nautilus_root = str(Path(__file__).resolve().parents[2])
        for p in [str(nautilus_root), str(project_root)]:
            if p not in sys.path:
                sys.path.insert(0, p)

        data_dir = tmp_path / "data"
        agg_dir = data_dir / "btcusdt" / "aggTrades"
        agg_dir.mkdir(parents=True)
        df = pd.DataFrame({
            "timestamp": [1_710_028_800_000],
            "price": [50000.0],
            "qty": [0.01],
            "is_buyer_maker": [False],
        })
        df.to_parquet(agg_dir / "2026-03-10.parquet")

        args = argparse.Namespace(
            date_from="2026-03-10",
            date_to="2026-03-10",
            strategy=None,
            symbol="btcusdt",
            data_dir=str(data_dir),
            strategies_dir=str(project_root / "backend" / "signals" / "strategies"),
            cache_dir=str(tmp_path / "cache"),
            chunk_days=30,
            warmup_days=0,
            imbalance_warmup_days=0,
            workers=1,
            verbose=False,
            dry_run=False,
            force=True,
        )
        chunk = [("2026-03-10", 1_710_028_800_000)]

        fake_engine = MagicMock()
        if end_side_effect is not None:
            fake_engine.end.side_effect = end_side_effect
        fake_snapper = MagicMock()
        fake_snapper.snapshots = []

        patches = [
            patch(
                "backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy",
                return_value=([], MagicMock()),
            ),
            patch("backend_nautilus.backtest.bar_snapshot_actor.BarSnapshotActor", return_value=fake_snapper),
            patch("nautilus_trader.backtest.engine.BacktestEngine", return_value=fake_engine),
            patch("backend_nautilus.data.catalog_helpers.trade_ticks_from_df", return_value=[]),
            patch("backend_nautilus.data.catalog_helpers.bars_from_df", return_value=[]),
        ]
        if replay_raises:
            from backend_nautilus.backtest.cache_build_core import ReplayDayOutcome

            patches.append(
                patch(
                    "scripts.build_cache_nautilus.replay_one_day",
                    return_value=ReplayDayOutcome(
                        ok=False, ticks=1, error=RuntimeError("synthetic replay failure")
                    ),
                )
            )

        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            from scripts.build_cache_nautilus import _build_chunk

            result = _build_chunk(chunk, "2026-03-10", args)
        return result, fake_engine

    def test_cli_records_shutdown_failure_in_result_errors(self, tmp_path) -> None:
        result, fake_engine = self._run_cli(
            tmp_path, end_side_effect=RuntimeError("shutdown boom")
        )
        fake_engine.end.assert_called_once()
        assert any("engine.end()" in e for e in result.errors), (
            f"CLI must record engine.end() failure in result.errors; got {result.errors}"
        )
        assert result.is_complete is False

    def test_cli_calls_engine_end_even_on_early_replay_error(self, tmp_path) -> None:
        result, fake_engine = self._run_cli(tmp_path, replay_raises=True)
        fake_engine.end.assert_called_once()
        assert result.days_failed == 1
        assert not result.is_complete
