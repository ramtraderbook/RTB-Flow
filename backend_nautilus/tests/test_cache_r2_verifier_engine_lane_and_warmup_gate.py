"""Round-2 Judgment-Day FIX 3 + FIX 4 — cache_verify.compare_entry_times.

FIX 3 (HIGH): the fresh lane driven by ``compare_entry_times`` now defaults to
the PRODUCTION ``nautilus_trader.backtest.engine.BacktestEngine`` dispatcher
(``fresh_lane="engine"``), not the hand-rolled ``build_registry_and_actors`` +
``run_replay_loop`` harness (kept only as an explicit, loudly-warned
``fresh_lane="harness"`` opt-in). A parity result obtained through the
harness does not certify parity against what production actually runs.

FIX 4 (MEDIUM): a cache built with ``warmup_days > 0`` compared against a
fresh lane that always cold-starts is now FAIL-CLOSED by default — a caller
must explicitly pass ``allow_warmup_mismatch=True`` to get a best-effort
result (with ``.warmup_mismatch=True``) instead of a ``WarmupMismatchError``.

These tests stub out ``evaluate_from_nautilus_cache`` / the fresh-lane
runners to keep them fast and deterministic — no aggTrades fixture data or a
real cache build is required (the real end-to-end path is already exercised
by ``test_cache_signal_parity.py``'s real-data companion test, which now
implicitly runs through the engine-based fresh lane by default).

WU6 (cribado-cache-hardening, Decision 4) note: the "no mismatch" trigger is
now boundary-based (``chunk_start_day < date_from``, resolved via
``_resolve_chunk_start_day`` against the on-disk cache) rather than
``warmup_days > 0`` alone. These tests use ``cache_dir="unused"`` with no real
on-disk artifact, so ``_resolve_chunk_start_day`` would otherwise always miss
(return ``None``) and fail closed regardless of the stubbed ``warmup_days`` —
tests asserting the "no preceding warmup" (chunk 0 / cold start) path now
ALSO stub ``_resolve_chunk_start_day`` directly (via ``_stub_no_preceding_warmup``)
to simulate ``chunk_start_day == date_from`` without needing a real cache dir.
"""
from __future__ import annotations

import inspect
import logging

import pytest

from backend_nautilus.backtest import cache_verify
from backend_nautilus.backtest.cache_verify import (
    WarmupMismatchError,
    compare_entry_times,
)


class _FakeSim:
    def __init__(self, entry_times: list[float]):
        class _Trade:
            def __init__(self, t):
                self.entry_time = t

        self.trade_history = [_Trade(t) for t in entry_times]


class _FakeStrategy:
    def __init__(self, entry_times: list[float]):
        self._sim = _FakeSim(entry_times)


def _stub_cache_eval(monkeypatch, *, warmup_days: list[int], cache_entries: list[float]):
    """Patch evaluate_from_nautilus_cache (imported locally inside
    compare_entry_times) so no real cache/data is touched."""

    def _fake_evaluate_from_nautilus_cache(**kwargs):
        metrics = {"cache_stats": {"warmup_days": warmup_days}}
        return ([], metrics, _FakeStrategy(cache_entries))

    monkeypatch.setattr(
        "backend_nautilus.backtest.nautilus_cache_evaluator.evaluate_from_nautilus_cache",
        _fake_evaluate_from_nautilus_cache,
    )


def _stub_no_preceding_warmup(monkeypatch, *, date_from: str):
    """WU6: patch ``_resolve_chunk_start_day`` to simulate a cold-started
    chunk 0 (``chunk_start_day == date_from``) without a real on-disk cache
    artifact — this is now the trigger the "no mismatch" tests need, since
    the gate is boundary-based rather than ``warmup_days``-flag-based."""

    monkeypatch.setattr(
        cache_verify, "_resolve_chunk_start_day", lambda **kwargs: date_from
    )


def _stub_cache_eval_missing_warmup_metadata(monkeypatch, *, cache_entries: list[float], cache_stats: dict | None = None):
    """Like ``_stub_cache_eval`` but the cache_stats dict has NO ``warmup_days``
    key at all (JD-A-005: distinguishes "unknown" from "explicitly zero")."""

    def _fake_evaluate_from_nautilus_cache(**kwargs):
        metrics = {"cache_stats": cache_stats if cache_stats is not None else {}}
        return ([], metrics, _FakeStrategy(cache_entries))

    monkeypatch.setattr(
        "backend_nautilus.backtest.nautilus_cache_evaluator.evaluate_from_nautilus_cache",
        _fake_evaluate_from_nautilus_cache,
    )


class TestFix3EngineIsDefaultFreshLane:
    def test_default_fresh_lane_is_engine(self):
        sig = inspect.signature(compare_entry_times)
        assert sig.parameters["fresh_lane"].default == "engine"

    def test_invalid_fresh_lane_rejected(self):
        with pytest.raises(ValueError, match="fresh_lane"):
            compare_entry_times(
                "whatever",
                date_from="2026-03-10",
                date_to="2026-03-10",
                cache_dir="unused",
                data_dir="unused",
                strategies_dir="unused",
                fresh_lane="bogus",
            )

    def test_harness_lane_selection_emits_loud_warning(self, monkeypatch, caplog):
        """Selecting the legacy harness dispatcher must be loud — a caller
        must not silently get a non-production-faithful comparison."""
        _stub_cache_eval(monkeypatch, warmup_days=[0], cache_entries=[])
        _stub_no_preceding_warmup(monkeypatch, date_from="2026-03-10")
        monkeypatch.setattr(
            cache_verify,
            "_run_fresh_replay_via_harness",
            lambda *a, **kw: _FakeStrategy([]),
        )

        with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.cache_verify"):
            result = compare_entry_times(
                "whatever",
                date_from="2026-03-10",
                date_to="2026-03-10",
                cache_dir="unused",
                data_dir="unused",
                strategies_dir="unused",
                fresh_lane="harness",
            )

        assert result.matches
        assert any(
            "harness" in rec.message and "does not certify parity" in rec.message
            for rec in caplog.records
        ), "harness selection must emit a loud, explicit warning"

    def test_engine_lane_selection_uses_the_production_engine_runner(self, monkeypatch):
        """fresh_lane='engine' (default) must route through
        _run_fresh_replay_via_engine, not the harness."""
        _stub_cache_eval(monkeypatch, warmup_days=[0], cache_entries=[])
        _stub_no_preceding_warmup(monkeypatch, date_from="2026-03-10")
        calls: list[str] = []
        monkeypatch.setattr(
            cache_verify,
            "_run_fresh_replay_via_engine",
            lambda *a, **kw: (calls.append("engine"), _FakeStrategy([]))[1],
        )
        monkeypatch.setattr(
            cache_verify,
            "_run_fresh_replay_via_harness",
            lambda *a, **kw: (calls.append("harness"), _FakeStrategy([]))[1],
        )

        compare_entry_times(
            "whatever",
            date_from="2026-03-10",
            date_to="2026-03-10",
            cache_dir="unused",
            data_dir="unused",
            strategies_dir="unused",
        )

        assert calls == ["engine"], "default fresh_lane must dispatch through the engine runner only"


class TestFix4WarmupMismatchFailClosed:
    def test_warmup_mismatch_raises_by_default(self, monkeypatch):
        _stub_cache_eval(monkeypatch, warmup_days=[14], cache_entries=[1.0])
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

    def test_warmup_mismatch_allowed_returns_flagged_result(self, monkeypatch):
        _stub_cache_eval(monkeypatch, warmup_days=[14], cache_entries=[1.0])
        monkeypatch.setattr(
            cache_verify, "_run_fresh_replay_via_engine", lambda *a, **kw: _FakeStrategy([1.0])
        )

        result = compare_entry_times(
            "whatever",
            date_from="2026-03-10",
            date_to="2026-03-10",
            cache_dir="unused",
            data_dir="unused",
            strategies_dir="unused",
            allow_warmup_mismatch=True,
        )

        assert result.warmup_mismatch is True
        assert result.matches  # both lanes stubbed with entries=[1.0]

    def test_no_mismatch_when_warmup_days_all_zero(self, monkeypatch):
        """WU6: renamed intent — the OLD trigger read this as "warmup_days
        all zero -> no mismatch"; the NEW boundary-based trigger reads it as
        "chunk_start_day == date_from (cold start / chunk 0) -> no
        mismatch", which is what ``_stub_no_preceding_warmup`` simulates.
        ``warmup_days=[0]`` is kept in the cache_stats stub only because it's
        realistic (a genuinely zero-warmup build), not because it drives the
        gate anymore."""
        _stub_cache_eval(monkeypatch, warmup_days=[0], cache_entries=[])
        _stub_no_preceding_warmup(monkeypatch, date_from="2026-03-10")
        monkeypatch.setattr(
            cache_verify, "_run_fresh_replay_via_engine", lambda *a, **kw: _FakeStrategy([])
        )

        result = compare_entry_times(
            "whatever",
            date_from="2026-03-10",
            date_to="2026-03-10",
            cache_dir="unused",
            data_dir="unused",
            strategies_dir="unused",
        )

        assert result.warmup_mismatch is False

    def test_no_mismatch_when_chunk_start_day_before_date_from_but_replay_succeeds(self, monkeypatch):
        """WU6 (Decision 4, new scenario): chunk_start_day < date_from -> a
        real warmup prefix exists -> the warmup-matched-replay branch runs
        and (on success) the result is reported as NOT a mismatch, same as
        the pre-WU6 JD-R3-002 FIX 2 behavior for warmup_days > 0 -- this
        locks in that the boundary-based trigger still reaches the existing
        matched-replay path, not just the new cold-start no-op case."""
        from datetime import datetime, timezone

        date_from = "2026-03-10"
        # Entry AT date_from's own timestamp -- the post-matched-replay
        # filter in compare_entry_times keeps only fresh entries with
        # ``t >= date_from_ms``, discarding warmup-period bookings.
        entry_ms = datetime.strptime(date_from, "%Y-%m-%d").replace(
            tzinfo=timezone.utc
        ).timestamp() * 1000

        _stub_cache_eval(monkeypatch, warmup_days=[60], cache_entries=[entry_ms])
        monkeypatch.setattr(
            cache_verify, "_resolve_chunk_start_day", lambda **kwargs: "2026-01-15"
        )
        monkeypatch.setattr(
            cache_verify, "_assert_single_chunk_range", lambda **kwargs: None
        )
        monkeypatch.setattr(
            cache_verify, "_run_fresh_replay_via_engine", lambda *a, **kw: _FakeStrategy([entry_ms])
        )

        result = compare_entry_times(
            "whatever",
            date_from=date_from,
            date_to=date_from,
            cache_dir="unused",
            data_dir="unused",
            strategies_dir="unused",
        )

        assert result.warmup_mismatch is False
        assert result.matches

    def test_missing_warmup_metadata_raises_by_default(self, monkeypatch):
        """JD-A-005: a cache_stats dict with NO 'warmup_days' key at all must
        NOT silently bypass the fail-closed gate the way the previous
        ``... or []`` fallback did — it must be treated as an unverifiable
        (unknown) warmup state, same as an explicit warmup_days > 0."""
        _stub_cache_eval_missing_warmup_metadata(monkeypatch, cache_entries=[1.0])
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

    def test_missing_warmup_metadata_allowed_returns_flagged_result(self, monkeypatch):
        _stub_cache_eval_missing_warmup_metadata(monkeypatch, cache_entries=[1.0])
        monkeypatch.setattr(
            cache_verify, "_run_fresh_replay_via_engine", lambda *a, **kw: _FakeStrategy([1.0])
        )

        result = compare_entry_times(
            "whatever",
            date_from="2026-03-10",
            date_to="2026-03-10",
            cache_dir="unused",
            data_dir="unused",
            strategies_dir="unused",
            allow_warmup_mismatch=True,
        )

        assert result.warmup_mismatch is True
        assert result.matches
