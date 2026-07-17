"""JD-R3-003 — compare_entry_times must be safely repeatable in one process.

Reported failure mode (JD Round 3): calling ``compare_entry_times`` a SECOND
time in the same process died natively (no Python traceback), meaning any
caller that loops over N strategies for screening (its whole purpose) would
silently lose every strategy after the first. The most plausible root cause
is BacktestEngine/logging/clock global state not being fully isolated
between successive ``_build_parity_engine`` calls — in particular, every
call previously reused the exact same LITERAL ``TraderId`` string
("RTB-SPOTCHECK-001" / "RTB-PARITY-ENGINE-001"), so a second in-process
engine construction collided with the first engine's identity in
NautilusTrader's kernel-level component registry, even after the first
engine's ``dispose()``.

Fix: mint a fresh, monotonically unique ``TraderId`` for every
``_build_parity_engine`` call (see ``_unique_trader_id`` in
``cache_verify.py``), so no two engines built in the same process ever share
an identity.

NOTE (honesty): the exact native crash reported in the JD audit could not be
reproduced in this environment across up to 3 sequential
``compare_entry_times`` calls even without this fix (same fixture data,
same strategy). This test still pins the REQUIRED invariant — repeatability
in one process — as a regression guard, and the TraderId-uniqueness fix
addresses the most plausible root cause described in the audit regardless.
"""
from __future__ import annotations

from pathlib import Path

import pytest


def _resolve_repo_data_dir() -> Path:
    """This is a git worktree (``.worktrees/<name>``) which does NOT have its
    own ``data/`` (gitignored, not checked out per-worktree)."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if parent.name == ".worktrees":
            return parent.parent / "data"
    return here.parent.parent.parent / "data"


_REPO_DATA_DIR = _resolve_repo_data_dir()
_FIXTURE_DAY = "2026-03-10"
_STRATEGIES_DIR = Path(str(Path(__file__).resolve().parents[2] / "backend" / "signals" / "strategies"))
_STRATEGY_NAME = "05152026_diagnostic_vwap_tap_fidelity"


def _requires_fixture() -> bool:
    from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

    try:
        resolve_data_dir([f"btcusdt/aggTrades/{_FIXTURE_DAY}.parquet"])
    except FileNotFoundError:
        return False
    return (_STRATEGIES_DIR / f"{_STRATEGY_NAME}.yaml").exists()


pytestmark = pytest.mark.skipif(
    not _requires_fixture(),
    reason=f"aggTrades fixture {_FIXTURE_DAY}.parquet or canary strategy not found",
)


class TestCompareEntryTimesRepeatableInOneProcess:
    def test_two_sequential_calls_both_succeed(self, tmp_path):
        from backend_nautilus.backtest.cache_verify import compare_entry_times
        from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
        from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

        data_dir = resolve_data_dir([f"btcusdt/aggTrades/{_FIXTURE_DAY}.parquet"])
        cache_dir = tmp_path / "nautilus_cache"

        cached_days, _, _ = build_nautilus_cache(
            date_from=_FIXTURE_DAY,
            date_to=_FIXTURE_DAY,
            symbol="btcusdt",
            data_dir=data_dir,
            cache_dir=cache_dir,
            strategy_name=_STRATEGY_NAME,
            strategies_dir=str(_STRATEGIES_DIR),
            chunk_days=1,
            warmup_days=0,
            force=True,
            verbose=False,
        )
        if cached_days == 0:
            pytest.skip("Cache build produced 0 cached days (data gap)")

        result_1 = compare_entry_times(
            _STRATEGY_NAME,
            date_from=_FIXTURE_DAY,
            date_to=_FIXTURE_DAY,
            cache_dir=cache_dir,
            data_dir=data_dir,
            strategies_dir=str(_STRATEGIES_DIR),
        )
        assert result_1 is not None
        assert isinstance(result_1.cache_entry_times_ms, list)

        # THE REGRESSION GUARD: a second call, in the SAME process, over the
        # SAME cache/window, must ALSO succeed and return a valid result —
        # not crash natively and silently lose every subsequent strategy in
        # a screening loop.
        result_2 = compare_entry_times(
            _STRATEGY_NAME,
            date_from=_FIXTURE_DAY,
            date_to=_FIXTURE_DAY,
            cache_dir=cache_dir,
            data_dir=data_dir,
            strategies_dir=str(_STRATEGIES_DIR),
        )
        assert result_2 is not None
        assert isinstance(result_2.cache_entry_times_ms, list)

        # Deterministic pipeline (CLAUDE.md core invariant): the SAME window
        # replayed twice must produce bit-identical entry times both lanes.
        assert result_2.cache_entry_times_ms == result_1.cache_entry_times_ms
        assert result_2.fresh_entry_times_ms == result_1.fresh_entry_times_ms
