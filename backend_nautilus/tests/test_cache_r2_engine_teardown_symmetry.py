"""Round-2 Judgment-Day FIX (JD-A-R2-001 / JD-A-R2-INFO-001) — fresh-engine
parity lane teardown symmetry.

``_run_fresh_replay_via_engine`` previously called ``engine.dispose()`` while
the Trader was still RUNNING (right after ``engine.run(streaming=True)``
inside ``replay_one_day``). That:

  1. logs an ``InvalidStateTrigger('RUNNING -> DISPOSE')`` error and skips the
     Trader's normal stop sequence (partial teardown: strategies/actors/
     component-clocks never properly freed).
  2. means this fresh lane NEVER calls ``strategy.on_stop()`` (-> ExitManager
     force_close_all), while the cache lane's ``_finalize_strategy``
     (nautilus_cache_evaluator.py) DOES call ``on_stop()`` before reading the
     trade history — a structural asymmetry: a position still OPEN at window
     end is booked into the cache lane's entry_times but omitted from the
     fresh lane's, a false-mismatch vector for ``compare_entry_times``.

The fix calls ``finalize_engine`` (which wraps ``engine.end()``) BEFORE
``engine.dispose()``, transitioning the Trader out of RUNNING first. These
tests verify the call-order fix at the unit level (fast, deterministic, no
strategy needs to actually have an open position) — the real end-to-end
open-at-end-position parity check is exercised by
``test_cache_signal_parity.py``'s real-data companion test, which routes
through this same fresh engine lane.
"""
from __future__ import annotations

from pathlib import Path

from backend_nautilus.backtest import cache_verify

def _resolve_repo_data_dir() -> Path:
    """This is a git worktree (``.worktrees/<name>``) which does NOT have its
    own ``data/`` (gitignored, not checked out per-worktree). The aggTrades
    fixture lives in the main repo checkout only — walk up looking for a
    ``.worktrees`` segment and redirect to the main repo root's ``data/``."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if parent.name == ".worktrees":
            return parent.parent / "data"
    return here.parent.parent.parent / "data"


_REPO_DATA_DIR = _resolve_repo_data_dir()
_FIXTURE_DAY = "2026-07-08"


class _FakeEngine:
    def __init__(self, call_log: list[str]):
        self._call_log = call_log

    def dispose(self) -> None:
        self._call_log.append("dispose")


class _FakeTrade:
    def __init__(self, t: float):
        self.entry_time = t


class _FakeSim:
    trade_history: list[_FakeTrade] = []


class _FakeStrategy:
    _sim = _FakeSim()


def _requires_fixture():
    agg_path = _REPO_DATA_DIR / "btcusdt" / "aggTrades" / f"{_FIXTURE_DAY}.parquet"
    return agg_path.exists()


import pytest

pytestmark = pytest.mark.skipif(
    not _requires_fixture(),
    reason=f"aggTrades fixture {_FIXTURE_DAY}.parquet not found under {_REPO_DATA_DIR}",
)


def _patch_common(monkeypatch, call_log: list[str]):
    fake_engine = _FakeEngine(call_log)
    fake_strategy = _FakeStrategy()

    def _fake_build_parity_engine(**kwargs):
        return fake_engine, object(), object(), fake_strategy, object(), []

    monkeypatch.setattr(cache_verify, "_build_parity_engine", _fake_build_parity_engine)

    from backend_nautilus.backtest.cache_build_core import ReplayDayOutcome

    def _fake_finalize_engine(engine, *, on_error=None):
        call_log.append("finalize_engine")

    def _fake_replay_one_day(**kwargs):
        call_log.append("replay_one_day")
        return ReplayDayOutcome(ok=True, ticks=0)

    monkeypatch.setattr(
        "backend_nautilus.backtest.cache_build_core.finalize_engine", _fake_finalize_engine
    )
    monkeypatch.setattr(
        "backend_nautilus.backtest.cache_build_core.replay_one_day", _fake_replay_one_day
    )
    return fake_engine, fake_strategy


class TestFreshEngineLaneTeardownOrder:
    def test_finalize_engine_called_before_dispose(self, monkeypatch):
        call_log: list[str] = []
        _patch_common(monkeypatch, call_log)

        result = cache_verify._run_fresh_replay_via_engine(
            "whatever",
            date_from=_FIXTURE_DAY,
            date_to=_FIXTURE_DAY,
            data_dir=_REPO_DATA_DIR,
            strategies_dir="unused",
        )

        assert result is not None
        assert "finalize_engine" in call_log
        assert "dispose" in call_log
        assert call_log.index("finalize_engine") < call_log.index("dispose"), (
            "finalize_engine (engine.end()) must run BEFORE engine.dispose() — "
            "disposing a still-RUNNING Trader logs InvalidStateTrigger and skips "
            "the normal stop sequence (on_stop -> force_close_all never fires)"
        )

    def test_dispose_still_runs_even_if_finalize_engine_raises(self, monkeypatch):
        """finalize_engine's own contract lets end() failures propagate when no
        on_error sink is given (see cache_build_core.finalize_engine docstring)
        — but the ``finally`` here must still reach dispose() so a raised
        end() failure doesn't ALSO leak the engine."""
        call_log: list[str] = []
        fake_engine, _ = _patch_common(monkeypatch, call_log)

        def _raising_finalize_engine(engine, *, on_error=None):
            call_log.append("finalize_engine_raised")
            raise RuntimeError("boom")

        monkeypatch.setattr(
            "backend_nautilus.backtest.cache_build_core.finalize_engine",
            _raising_finalize_engine,
        )

        with pytest.raises(RuntimeError, match="boom"):
            cache_verify._run_fresh_replay_via_engine(
                "whatever",
                date_from=_FIXTURE_DAY,
                date_to=_FIXTURE_DAY,
                data_dir=_REPO_DATA_DIR,
                strategies_dir="unused",
            )

        assert "dispose" in call_log, "dispose() must still run even if finalize_engine raises"
