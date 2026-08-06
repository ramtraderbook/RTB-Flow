"""JD-R3-002 FIX 2 — warmup-matched fresh lane lets the parity gate certify a
production cache built with warmup_days > 0.

Before this fix, ``compare_entry_times`` ALWAYS ran its fresh replay lane
cold-started at ``date_from`` with no warmup-tick replay (Round-2 JD FIX 4),
so any cache built with ``warmup_days > 0`` (i.e. any real production cache
— ``build_nautilus_cache``, and the since-retired legacy builder, default to a
non-zero warmup) unconditionally raised ``WarmupMismatchError`` unless the caller
passed ``allow_warmup_mismatch=True``, which downgrades the result to
"best-effort, not fully trustworthy". The gate could never PASS a genuine
production cache without that escape hatch — defeating its purpose as a
certification gate.

Fix: resolve the cache's build-time ``chunk_start_day`` metadata for
``date_from`` and, when found, run the fresh lane's replay from THAT day
instead of cold-starting at ``date_from`` — an apples-to-apples comparison,
matching exactly how the cache build itself seeded indicator state. This
lets ``compare_entry_times`` succeed WITHOUT ``allow_warmup_mismatch=True``
on a correctly-built cache.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend_nautilus.backtest import cache_verify
from backend_nautilus.backtest.cache_verify import compare_entry_times


class _FakeTrade:
    def __init__(self, t: float):
        self.entry_time = t


class _FakeSim:
    def __init__(self, entry_times: list[float]):
        self.trade_history = [_FakeTrade(t) for t in entry_times]


class _FakeStrategy:
    def __init__(self, entry_times: list[float]):
        self._sim = _FakeSim(entry_times)


_DAY_MS = 86_400_000.0


def _stub_cache_eval(monkeypatch, *, warmup_days: list[int], cache_entries: list[float]):
    def _fake_evaluate_from_nautilus_cache(**kwargs):
        metrics = {"cache_stats": {"warmup_days": warmup_days}}
        return ([], metrics, _FakeStrategy(cache_entries))

    monkeypatch.setattr(
        "backend_nautilus.backtest.nautilus_cache_evaluator.evaluate_from_nautilus_cache",
        _fake_evaluate_from_nautilus_cache,
    )


class TestWarmupMatchedFreshLaneMockedUnit:
    """Fast, deterministic unit tests — no real cache build or aggTrades
    fixture required. Mocks ``evaluate_from_nautilus_cache``,
    ``_resolve_chunk_start_day``, and ``_run_fresh_replay_via_engine`` to
    isolate exactly the warmup-matched-replay wiring FIX 2 adds."""

    def test_resolved_chunk_start_day_avoids_the_warmup_mismatch_error(self, monkeypatch):
        _stub_cache_eval(monkeypatch, warmup_days=[14], cache_entries=[])
        monkeypatch.setattr(
            cache_verify, "_resolve_chunk_start_day", lambda **kw: "2026-02-24"
        )
        captured_kwargs: dict = {}

        def _fake_run_fresh_replay_via_engine(*a, **kw):
            captured_kwargs.update(kw)
            return _FakeStrategy([])

        monkeypatch.setattr(
            cache_verify, "_run_fresh_replay_via_engine", _fake_run_fresh_replay_via_engine
        )

        # THE FIX: must NOT raise WarmupMismatchError, even with
        # warmup_days=[14] and no allow_warmup_mismatch=True — a
        # chunk_start_day was resolved, so a warmup-matched replay is used
        # instead of failing closed.
        result = compare_entry_times(
            "whatever",
            date_from="2026-03-10",
            date_to="2026-03-10",
            cache_dir="unused",
            data_dir="unused",
            strategies_dir="unused",
        )

        assert result.warmup_mismatch is False, (
            "a successfully warmup-matched replay must be reported as NOT a "
            "mismatch (apples-to-apples comparison)"
        )
        assert captured_kwargs.get("warmup_start_date") == "2026-02-24", (
            "the resolved chunk_start_day must be forwarded to the fresh "
            "engine lane as its warmup_start_date"
        )

    def test_warmup_period_trades_are_excluded_from_the_fresh_entry_times(self, monkeypatch):
        """A warmup-matched replay may book trades DURING the warmup window
        (mirrors the cache build's own throwaway build-time strategy) — those
        must be filtered out before comparing, since the cache-eval lane
        never evaluates anything before date_from."""
        _stub_cache_eval(monkeypatch, warmup_days=[14], cache_entries=[3 * _DAY_MS])
        monkeypatch.setattr(
            cache_verify, "_resolve_chunk_start_day", lambda **kw: "2026-02-24"
        )

        # date_from in this test is a real calendar date ("2026-03-10"); the
        # fake strategy's trade timestamps are relative to the REAL date_from
        # ms, computed the same way compare_entry_times does internally.
        from datetime import datetime, timezone

        real_date_from_ms = datetime.strptime("2026-03-10", "%Y-%m-%d").replace(
            tzinfo=timezone.utc
        ).timestamp() * 1000
        warmup_trade_ms = real_date_from_ms - 1_000.0
        target_trade_ms = real_date_from_ms + 1_000.0

        monkeypatch.setattr(
            cache_verify,
            "_run_fresh_replay_via_engine",
            lambda *a, **kw: _FakeStrategy([warmup_trade_ms, target_trade_ms]),
        )

        result = compare_entry_times(
            "whatever",
            date_from="2026-03-10",
            date_to="2026-03-10",
            cache_dir="unused",
            data_dir="unused",
            strategies_dir="unused",
        )

        assert result.fresh_entry_times_ms == [target_trade_ms], (
            "the warmup-period trade (booked before date_from) must be "
            "filtered out; only the target-window trade must survive"
        )

    def test_no_chunk_start_day_resolved_keeps_the_old_fail_closed_behavior(self, monkeypatch):
        """Legacy cache with no chunk_start_day metadata (or cache_dir simply
        doesn't resolve) — must fall back to the OLD Round-2 JD FIX 4
        fail-closed behavior unchanged."""
        from backend_nautilus.backtest.cache_verify import WarmupMismatchError

        _stub_cache_eval(monkeypatch, warmup_days=[14], cache_entries=[1.0])
        monkeypatch.setattr(cache_verify, "_resolve_chunk_start_day", lambda **kw: None)
        monkeypatch.setattr(
            cache_verify, "_run_fresh_replay_via_engine", lambda *a, **kw: _FakeStrategy([1.0])
        )

        with pytest.raises(WarmupMismatchError):
            compare_entry_times(
                "whatever",
                date_from="2026-03-10",
                date_to="2026-03-10",
                cache_dir="unused",
                data_dir="unused",
                strategies_dir="unused",
            )


def _resolve_repo_data_dir() -> Path:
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


@pytest.mark.skipif(
    not _requires_fixture(),
    reason=f"aggTrades fixture {_FIXTURE_DAY}.parquet or canary strategy not found",
)
class TestWarmupMatchedFreshLaneCertifiesProductionCache:
    def test_cache_with_warmup_days_does_not_raise_and_is_not_reported_as_a_mismatch(
        self, tmp_path
    ):
        from backend_nautilus.backtest.cache_verify import compare_entry_times
        from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
        from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

        data_dir = resolve_data_dir([f"btcusdt/aggTrades/{_FIXTURE_DAY}.parquet"])
        cache_dir = tmp_path / "nautilus_cache"

        # warmup_days=1 injects one leading warmup day (2026-03-09, whose
        # parquet is absent from the fixture set — tolerated by both the
        # build's own skip-missing-day policy AND the fresh lane's mirrored
        # policy). chunk_start_day is still recorded as 2026-03-09.
        cached_days, _, _ = build_nautilus_cache(
            date_from=_FIXTURE_DAY,
            date_to=_FIXTURE_DAY,
            symbol="btcusdt",
            data_dir=data_dir,
            cache_dir=cache_dir,
            strategy_name=_STRATEGY_NAME,
            strategies_dir=str(_STRATEGIES_DIR),
            chunk_days=1,
            warmup_days=1,
            force=True,
            verbose=False,
        )
        if cached_days == 0:
            pytest.skip("Cache build produced 0 cached days (data gap)")

        # THE FIX: no allow_warmup_mismatch=True needed — must NOT raise
        # WarmupMismatchError even though this cache was built with
        # warmup_days=1 > 0.
        result = compare_entry_times(
            _STRATEGY_NAME,
            date_from=_FIXTURE_DAY,
            date_to=_FIXTURE_DAY,
            cache_dir=cache_dir,
            data_dir=data_dir,
            strategies_dir=str(_STRATEGIES_DIR),
        )

        assert result.warmup_mismatch is False, (
            "a successfully warmup-matched replay must not be reported as a "
            "mismatch — the comparison is apples-to-apples"
        )
        assert isinstance(result.cache_entry_times_ms, list)
        assert isinstance(result.fresh_entry_times_ms, list)
