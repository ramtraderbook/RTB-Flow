"""Fail-closed `--use-catalog`/depth-raw_l2 guard (JD round2 fix W5).

The `--use-catalog` day-loop in `scripts/run_backtest_nautilus.py` is a
SEPARATE code path from the default (non-catalog) day-loop and was never
routed through `_run_day_chunked_by_subwindow()` (JD round1 dayloop fix
scope: non-catalog loop only). It still feeds a WHOLE DAY of ticks/bars/
depth/raw-L2 via one `engine.add_data()` + a single `run()`/`clear_data()`
cycle — for a depth/raw-L2-active plan (a ~1000-level/side REST-seeded book)
this reproduces the SAME empirically-measured ~28GB/day engine-side
accumulation the non-catalog loop's sub-window chunking closes.

`_abort_if_catalog_depth_conflict` closes this residual FAIL-CLOSED (per the
project idiom already used by `_abort_if_cache_depth_conflict`/
`_abort_if_compat_drops_depth`): `--use-catalog` combined with a depth/
raw-L2-active plan aborts loudly (`sys.exit(1)`) instead of silently running
into the OOM, pointing the operator at the default (chunked) lane.

Run via .venv-nautilus ONLY:
    C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_catalog_depth_guard.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)


class TestCatalogDepthConflictGuard:
    def test_catalog_plus_depth_active_aborts(self, capsys):
        from scripts.run_backtest_nautilus import _abort_if_catalog_depth_conflict

        with pytest.raises(SystemExit) as exc_info:
            _abort_if_catalog_depth_conflict(
                use_catalog=True, depth_active=True, raw_l2_active=False
            )

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "--use-catalog" in captured.out
        assert "_run_day_chunked_by_subwindow" in captured.out

    def test_catalog_plus_raw_l2_active_aborts(self, capsys):
        from scripts.run_backtest_nautilus import _abort_if_catalog_depth_conflict

        with pytest.raises(SystemExit) as exc_info:
            _abort_if_catalog_depth_conflict(
                use_catalog=True, depth_active=False, raw_l2_active=True
            )

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "--use-catalog" in captured.out

    def test_catalog_plus_both_active_aborts(self, capsys):
        from scripts.run_backtest_nautilus import _abort_if_catalog_depth_conflict

        with pytest.raises(SystemExit):
            _abort_if_catalog_depth_conflict(
                use_catalog=True, depth_active=True, raw_l2_active=True
            )

    def test_catalog_without_depth_or_raw_l2_is_unaffected(self):
        from scripts.run_backtest_nautilus import _abort_if_catalog_depth_conflict

        # Must not raise — the vast majority of --use-catalog runs (no depth/
        # raw-L2 actor in the plan) are untouched by this guard.
        _abort_if_catalog_depth_conflict(
            use_catalog=True, depth_active=False, raw_l2_active=False
        )

    def test_non_catalog_with_depth_active_is_unaffected(self):
        from scripts.run_backtest_nautilus import _abort_if_catalog_depth_conflict

        # The default (non-catalog) lane IS chunked (JD round1 dayloop fix) —
        # this guard is scoped to --use-catalog only, must never fire here.
        _abort_if_catalog_depth_conflict(
            use_catalog=False, depth_active=True, raw_l2_active=True
        )

    def test_non_catalog_without_depth_or_raw_l2_is_unaffected(self):
        from scripts.run_backtest_nautilus import _abort_if_catalog_depth_conflict

        _abort_if_catalog_depth_conflict(
            use_catalog=False, depth_active=False, raw_l2_active=False
        )
