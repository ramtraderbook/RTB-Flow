"""JD-A-R5 FIX M3 — the cache lane must not silently certify parity/screening
results over an UNCLEAN evaluation (``_evaluate()`` raised on some snapshots,
or a registry write was dropped).

Before this fix:
  (a) ``compare_entry_times`` never inspected ``eval_clean``/``eval_errors``/
      ``dropped_values`` on the cache-eval side at all — a strategy whose
      ``_evaluate()`` throws on some snapshots could still be reported as a
      trusted ``.matches`` parity result.
  (b) ``_finalize_strategy`` always stamped ``result_class="SCREENING"``
      (unless the strategy was outright INVALID) regardless of
      ``eval_clean`` — a ranking consumer keying off ``result_class`` alone
      (ignoring the ``eval_clean`` metric) had no unmissable signal that a
      result came from an unclean evaluation.

Fix:
  (a) ``compare_entry_times`` now fails closed by default (raises
      ``ParityUnreliableError``) when the cache-eval metrics report
      ``eval_clean=False`` (i.e. ``eval_errors>0`` or ``dropped_values>0``).
      An explicit ``allow_unreliable_eval=True`` downgrades this to a
      best-effort result with ``.parity_unreliable=True`` set.
  (b) ``_finalize_strategy`` now stamps ``result_class="UNRELIABLE"``
      (distinct from ``SCREENING``/``INVALID``) whenever ``eval_clean`` is
      False and the strategy was not already ``INVALID``.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    StrategyContext,
    _finalize_strategy,
)


class _FakeSim:
    def __init__(self):
        self.trade_history = []
        self.equity_curve = []
        self.capital = 500.0


class _FakeStrategy:
    def __init__(self):
        self._sim = _FakeSim()

    def on_stop(self):
        pass


def _make_ctx(*, eval_errors: int = 0, dropped_values: int = 0, invalid: bool = False) -> StrategyContext:
    return StrategyContext(
        registry=SimpleNamespace(),
        bridge=SimpleNamespace(),
        strategy=_FakeStrategy(),
        dropped_values=dropped_values,
        eval_errors=eval_errors,
        invalid_strategy=invalid,
    )


_CACHE_CONTEXT = SimpleNamespace(
    code_hash="deadbeef",
    actor_plan_hash="cafef00d",
    execution_mode="compat_fixed_slippage",
)


class TestResultClassUnreliable:
    def test_clean_eval_stays_screening(self):
        ctx = _make_ctx()
        _, metrics, _ = _finalize_strategy(
            ctx,
            initial_capital=500.0,
            cache_path=__import__("pathlib").Path("."),
            requested_dates=["2026-03-10"],
            validated_dates=["2026-03-10"],
            cache_context=_CACHE_CONTEXT,
        )
        assert metrics["eval_clean"] is True
        assert metrics["result_class"] == "SCREENING"

    def test_eval_errors_marks_unreliable(self):
        ctx = _make_ctx(eval_errors=2)
        _, metrics, _ = _finalize_strategy(
            ctx,
            initial_capital=500.0,
            cache_path=__import__("pathlib").Path("."),
            requested_dates=["2026-03-10"],
            validated_dates=["2026-03-10"],
            cache_context=_CACHE_CONTEXT,
        )
        assert metrics["eval_clean"] is False
        assert metrics["result_class"] == "UNRELIABLE"

    def test_dropped_values_marks_unreliable(self):
        ctx = _make_ctx(dropped_values=3)
        _, metrics, _ = _finalize_strategy(
            ctx,
            initial_capital=500.0,
            cache_path=__import__("pathlib").Path("."),
            requested_dates=["2026-03-10"],
            validated_dates=["2026-03-10"],
            cache_context=_CACHE_CONTEXT,
        )
        assert metrics["eval_clean"] is False
        assert metrics["result_class"] == "UNRELIABLE"

    def test_invalid_takes_priority_over_unreliable(self):
        ctx = _make_ctx(eval_errors=1, invalid=True)
        ctx.invalid_error = "some contract error"
        _, metrics, _ = _finalize_strategy(
            ctx,
            initial_capital=500.0,
            cache_path=__import__("pathlib").Path("."),
            requested_dates=["2026-03-10"],
            validated_dates=["2026-03-10"],
            cache_context=_CACHE_CONTEXT,
        )
        assert metrics["result_class"] == "INVALID"


class TestCompareEntryTimesFailsClosedOnUncleanEval:
    def test_raises_by_default_on_unclean_cache_eval(self, monkeypatch):
        from backend_nautilus.backtest import cache_verify as cv

        fake_metrics = {
            "cache_stats": {"warmup_days": [0]},
            "eval_errors": 1,
            "dropped_values": 0,
            "eval_clean": False,
            "result_class": "SCREENING",
        }
        fake_strategy = _FakeStrategy()

        def _fake_evaluate(**kwargs):
            return [], fake_metrics, fake_strategy

        monkeypatch.setattr(
            "backend_nautilus.backtest.nautilus_cache_evaluator.evaluate_from_nautilus_cache",
            _fake_evaluate,
        )

        with pytest.raises(cv.ParityUnreliableError):
            cv.compare_entry_times(
                "fake_strategy",
                date_from="2026-03-10",
                date_to="2026-03-10",
                cache_dir="/nonexistent/cache",
                data_dir="/nonexistent/data",
                strategies_dir="/nonexistent/strategies",
            )

    def test_allow_unreliable_eval_downgrades_to_flagged_result(self, monkeypatch):
        from backend_nautilus.backtest import cache_verify as cv

        fake_metrics = {
            "cache_stats": {"warmup_days": [0]},
            "eval_errors": 1,
            "dropped_values": 0,
            "eval_clean": False,
            "result_class": "SCREENING",
        }
        fake_strategy = _FakeStrategy()

        def _fake_evaluate(**kwargs):
            return [], fake_metrics, fake_strategy

        monkeypatch.setattr(
            "backend_nautilus.backtest.nautilus_cache_evaluator.evaluate_from_nautilus_cache",
            _fake_evaluate,
        )

        def _fake_fresh_replay(*args, **kwargs):
            return fake_strategy

        monkeypatch.setattr(cv, "_run_fresh_replay_via_engine", _fake_fresh_replay)
        # WU6 (cribado-cache-hardening, Decision 4): the warmup-mismatch
        # gate is now boundary-based (chunk_start_day vs date_from), resolved
        # via an on-disk cache read that this test's nonexistent cache_dir
        # cannot satisfy. Stub a cold-started chunk 0 (no preceding warmup)
        # so this test still exercises ONLY the unclean-eval downgrade path
        # it's named for, not an incidental warmup-mismatch fail-closed.
        monkeypatch.setattr(cv, "_resolve_chunk_start_day", lambda **kwargs: "2026-03-10")

        result = cv.compare_entry_times(
            "fake_strategy",
            date_from="2026-03-10",
            date_to="2026-03-10",
            cache_dir="/nonexistent/cache",
            data_dir="/nonexistent/data",
            strategies_dir="/nonexistent/strategies",
            allow_unreliable_eval=True,
        )
        assert result.parity_unreliable is True
