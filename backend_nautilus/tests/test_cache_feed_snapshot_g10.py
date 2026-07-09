"""G10 minors — _feed_snapshot hardening.

1. BacktestInvalidStrategyError (a deliberate contract/abort error re-raised
   by yaml_signal_strategy.py, e.g. an inactive `depth` module condition)
   must propagate out of _feed_snapshot and abort the run instead of being
   swallowed by the bare `except Exception` and miscounted as an ordinary
   eval_errors observability metric.
2. Price guard is hoisted above the exit loop: an invalid price must
   short-circuit BEFORE any exit is evaluated (mirrors fresh replay's
   on_bar, which returns on invalid price before evaluating exits), while
   the unconditional `_maybe_daily_reset` must still fire first.
"""
from __future__ import annotations

import pytest

from datetime import datetime, timezone

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    _build_strategy_context,
    _feed_snapshot,
    _snapshot_timestamp_ms,
)
from backend_nautilus.signals.models import BacktestInvalidStrategyError


def test_backtest_invalid_strategy_error_propagates_out_of_feed_snapshot():
    ctx = _build_strategy_context(
        strategy_name="momentum_long",
        date_from="2026-03-10",
        date_to="2026-03-10",
    )

    def _boom(ts_ms):
        raise BacktestInvalidStrategyError("depth module inactive in precise")

    ctx.strategy._evaluate = _boom

    snapshot = {"ohlcv_close": 50_000.0}
    with pytest.raises(BacktestInvalidStrategyError):
        _feed_snapshot(ctx, snapshot, ts_event_ms=1_710_028_800_000)

    # Must NOT have been miscounted as an ordinary eval error.
    assert ctx.eval_errors == 0


def test_generic_eval_exception_still_counted_and_swallowed():
    ctx = _build_strategy_context(
        strategy_name="momentum_long",
        date_from="2026-03-10",
        date_to="2026-03-10",
    )

    def _boom(ts_ms):
        raise ValueError("unexpected")

    ctx.strategy._evaluate = _boom

    snapshot = {"ohlcv_close": 50_000.0}
    # Must not raise — genuinely-unexpected exceptions stay swallowed.
    _feed_snapshot(ctx, snapshot, ts_event_ms=1_710_028_800_000)
    assert ctx.eval_errors == 1


def test_invalid_price_short_circuits_before_exit_loop():
    """An invalid-price snapshot must NOT drive _check_exit_at_price, but the
    unconditional daily reset must still have fired."""
    ctx = _build_strategy_context(
        strategy_name="momentum_long",
        date_from="2026-03-10",
        date_to="2026-03-10",
    )
    ctx.strategy._current_position = object()  # sentinel: pretend a position is open

    calls: list[float] = []

    def _fake_check_exit(price, ts_ms, skip_condition_exits=False):
        calls.append(price)
        return False

    ctx.strategy._check_exit_at_price = _fake_check_exit

    # No valid ohlcv_close anywhere in the snapshot -> invalid price.
    snapshot = {"ohlcv_close": None}
    _feed_snapshot(ctx, snapshot, ts_event_ms=1_710_028_800_000)

    assert calls == [], "exit loop must not run when the price is invalid"
    # _maybe_daily_reset ran unconditionally: _last_day was updated even
    # though the snapshot carried no valid price.
    assert ctx.strategy._last_day != -1


def test_snapshot_timestamp_ms_honors_legit_zero_ts_event_ms():
    """A legit ts_event_ms == 0 (epoch) must be honored, not treated as
    missing and fall through to ts_capture/day_dt fallbacks."""
    day_dt = datetime(2026, 3, 10, tzinfo=timezone.utc)
    snap = {"ts_event_ms": 0, "ts_capture": 1_710_000_000}
    assert _snapshot_timestamp_ms(snap, day_dt) == 0


def test_snapshot_timestamp_ms_honors_legit_zero_timestamp_ms_fallback():
    day_dt = datetime(2026, 3, 10, tzinfo=timezone.utc)
    snap = {"timestamp_ms": 0, "ts_capture": 1_710_000_000}
    assert _snapshot_timestamp_ms(snap, day_dt) == 0


def test_snapshot_timestamp_ms_honors_legit_zero_ts_capture():
    day_dt = datetime(2026, 3, 10, tzinfo=timezone.utc)
    snap = {"ts_capture": 0}
    assert _snapshot_timestamp_ms(snap, day_dt) == 0
