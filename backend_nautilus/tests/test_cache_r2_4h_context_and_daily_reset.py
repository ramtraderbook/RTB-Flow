"""Round-2 Judgment-Day FIX 1 + FIX 2 — cache-lane 4h context refresh and
midnight daily-reset ±1 bar divergence.

FIX 1 (CRITICAL): the fresh replay's ``on_bar(bar_type=4h)`` calls
``_update_context(now_ms)`` UNCONDITIONALLY at every 4h bar close, regardless
of an open position. The Cribado cache lane (``_feed_snapshot`` in
``nautilus_cache_evaluator.py``) had no equivalent — its only context refresh
lived inside ``_evaluate()``, gated behind that function's position-open
early-return, so MarketMode classification (and ``context_invalidation``
exits) went stale for the entire life of any open position. These tests spy
on ``strategy._update_context`` to assert the cache lane now fires it exactly
once per 4h boundary crossing, mirroring ``on_bar(4h)`` — not on every 5m
snapshot, and not gated behind position state.

FIX 2 (CRITICAL): the cache lane calls ``_maybe_daily_reset`` directly from
``_feed_snapshot`` with the snapshot's own ``ts_event_ms``. The 5m snapshot
that closes the [23:55, 00:00) bar carries ``ts_event_ms`` == the NEW day's
midnight — resetting the counter for that exact call means the midnight-close
bar's own _evaluate() sees an ALREADY-RESET counter. In the fresh replay, the
reset lives in ``on_trade_tick`` (dispatched per raw tick), and the
midnight-close BAR's own ``_evaluate()`` is decided against the OLD day's
counter — the reset only takes effect starting with the NEXT bar. These tests
assert the cache lane now matches: the midnight-boundary snapshot itself does
NOT observe a reset counter; the reset only lands on the following snapshot.

Both fixes are exercised entirely through the real production code path
(``_build_strategy_context`` + ``_feed_snapshot``) with synthetic timestamps —
no aggTrades fixture data required.
"""
from __future__ import annotations

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    _build_strategy_context,
    _feed_snapshot,
)

_PERIOD_4H_MS = 4 * 3600 * 1_000  # 14_400_000
_DAY_MS = 86_400_000


def _base_snapshot(price: float = 50_000.0) -> dict:
    return {"ohlcv_close": price}


class TestFix1FourHourContextRefresh:
    def test_no_refresh_on_the_very_first_snapshot(self):
        """First snapshot ever fed only records the boundary — on_bar(4h)
        never fires before the first 4h bar actually closes, so
        _update_context must not be called here either."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        calls: list[float] = []
        ctx.strategy._update_context = lambda now_ms: calls.append(now_ms)
        # Isolate the boundary-crossing logic under test from _evaluate()'s
        # PRE-EXISTING, unrelated lazy context refresh: _build_strategy_context
        # cold-seeds strategy._context via context_evaluator.evaluate(0.0, 0.0)
        # (valid_until=0.0), which _evaluate()'s own staleness check
        # (ctx_was_valid) always finds invalid on the very first call — that
        # cold-start artifact is orthogonal to the 4h-boundary crossing this
        # test exercises.
        ctx.strategy._evaluate = lambda now_ms: None

        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=0)

        assert calls == []
        assert ctx.last_4h_boundary_ms == 0

    def test_no_refresh_mid_4h_window(self):
        """Two snapshots that both land inside the SAME 4h period must not
        trigger a redundant _update_context call — only a boundary crossing
        does."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        calls: list[float] = []
        ctx.strategy._update_context = lambda now_ms: calls.append(now_ms)
        ctx.strategy._evaluate = lambda now_ms: None  # isolate from the pre-existing cold-start lazy refresh

        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=0)
        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=5 * 60 * 1_000)  # +5min, same period

        assert calls == [], "must not fire mid-4h-window, only on a boundary crossing"

    def test_refresh_fires_exactly_once_on_boundary_crossing_with_open_position(self):
        """The core FIX 1 assertion: crossing a 4h boundary triggers exactly
        ONE _update_context call, and it fires even while a position is
        OPEN — mirroring on_bar(4h), which is never gated on position state
        (unlike the cache lane's OLD lazy refresh inside _evaluate())."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        calls: list[float] = []
        ctx.strategy._update_context = lambda now_ms: calls.append(now_ms)
        # Bypass real exit machinery — this test only cares about the context
        # refresh call pattern, not exit/PnL behavior (mirrors the pattern in
        # test_cache_feed_snapshot_g10.py::test_invalid_price_short_circuits...).
        ctx.strategy._check_exit_at_price = lambda *a, **kw: False
        ctx.strategy._evaluate = lambda now_ms: None  # isolate from the pre-existing cold-start lazy refresh
        ctx.strategy._current_position = object()  # sentinel: position OPEN

        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=0)  # seeds boundary, no call
        assert calls == []

        # Crosses into the next 4h period.
        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=_PERIOD_4H_MS)
        assert calls == [float(_PERIOD_4H_MS)], (
            "context must refresh exactly once at the 4h boundary crossing, "
            "even with an open position"
        )

        # Still inside the SAME (new) 4h period — no further call.
        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=_PERIOD_4H_MS + 5 * 60 * 1_000)
        assert calls == [float(_PERIOD_4H_MS)], "no spurious refresh mid-window after the crossing"

        # Crosses into the THIRD 4h period -> a second call.
        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=2 * _PERIOD_4H_MS)
        assert calls == [float(_PERIOD_4H_MS), float(2 * _PERIOD_4H_MS)]

    def test_boundary_snapshots_exit_loop_still_sees_the_old_context(self):
        """Round-2 JD FIX (JD-A-001): at the boundary-crossing snapshot itself,
        the exit loop (_check_exit_at_price) must run and observe the OLD
        context BEFORE _update_context is applied — the refresh must only take
        effect starting with the NEXT snapshot's exit loop. This mirrors the
        fresh replay, where the coincident 5m bar's on_bar dispatches (and
        therefore its exit-loop-driven _evaluate) strictly BEFORE the 4h bar's
        on_bar(4h) -> _update_context, per the fixed _ALL_TFS dispatch order.

        Previously _update_context was invoked BEFORE the exit loop on the
        boundary snapshot itself, letting a context_invalidation exit fire one
        5m bar earlier than the replay (freeing the position gate early and
        shifting the next entry_time by -1 bar)."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        call_order: list[str] = []
        ctx.strategy._update_context = lambda now_ms: call_order.append("update_context")

        def _spy_check_exit(*_a, **_kw):
            call_order.append("check_exit")
            return False

        ctx.strategy._check_exit_at_price = _spy_check_exit
        ctx.strategy._evaluate = lambda now_ms: None
        ctx.strategy._current_position = object()  # sentinel: position OPEN so the exit loop runs

        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=0)  # seeds boundary, no exit loop call recorded yet
        call_order.clear()

        # Crosses into the next 4h period WHILE a position is open: the exit
        # loop for THIS snapshot must run (and thus be recorded) strictly
        # BEFORE update_context is applied.
        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=_PERIOD_4H_MS)

        assert "check_exit" in call_order
        assert "update_context" in call_order
        assert call_order.index("check_exit") < call_order.index("update_context"), (
            "the boundary snapshot's exit loop must observe the OLD context — "
            "_update_context must be applied AFTER the exit loop, not before"
        )


class TestJdAR2Fix002DeferredRefreshOnInvalidPrice:
    """JD-A-R2-002: a 4h boundary crossing detected on a snapshot with an
    INVALID price (G10 early-return, ``ohlcv_close <= 0``) must NOT be
    dropped. The crossing must stay pending and the refresh must fire on the
    next snapshot with a valid price — mirroring the replay's on_bar(4h),
    which refreshes unconditionally regardless of the 5m price guard.

    Before the fix, ``ctx.last_4h_boundary_ms`` advanced to the new boundary
    in the SAME statement that set the (local, non-persistent)
    ``_context_refresh_due`` flag — so the G10 early-return below it silently
    consumed the crossing without ever calling ``_update_context``.
    """

    def test_refresh_is_dropped_without_the_fix_is_now_applied_on_next_valid_snapshot(self):
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        calls: list[float] = []
        ctx.strategy._update_context = lambda now_ms: calls.append(now_ms)
        ctx.strategy._evaluate = lambda now_ms: None

        # Seed the first boundary (no call expected).
        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=0)
        assert calls == []
        assert ctx.last_4h_boundary_ms == 0

        # Crosses into the next 4h period, but with an INVALID price — the
        # G10 guard early-returns before the deferred _update_context call.
        _feed_snapshot(ctx, _base_snapshot(price=0.0), ts_event_ms=_PERIOD_4H_MS)
        assert calls == [], "refresh must not fire on the invalid-price snapshot itself"
        assert ctx.last_4h_boundary_ms == 0, (
            "the boundary must NOT advance while the refresh is still pending — "
            "advancing here (the pre-fix behavior) would silently drop the crossing"
        )
        assert ctx.context_refresh_pending is True

        # Next snapshot has a valid price, still within the SAME (new) 4h
        # period — the deferred refresh must fire now, not be lost.
        _feed_snapshot(
            ctx, _base_snapshot(), ts_event_ms=_PERIOD_4H_MS + 5 * 60 * 1_000
        )
        assert calls == [float(_PERIOD_4H_MS + 5 * 60 * 1_000)], (
            "the pending refresh must fire on the first valid-price snapshot "
            "after the crossing, not be dropped"
        )
        assert ctx.context_refresh_pending is False
        assert ctx.last_4h_boundary_ms == _PERIOD_4H_MS


class TestFix2MidnightDailyResetOffByOneBar:
    def test_midnight_close_bar_still_sees_the_old_days_counter(self):
        """The snapshot whose ts_event_ms IS the new day's midnight (the
        5m bar that closes [23:55, 00:00)) must NOT observe a reset counter —
        the reset must land starting with the NEXT snapshot, mirroring the
        fresh replay (on_trade_tick reset dispatches after that bar's own
        on_bar(5m)->_evaluate())."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-11",
        )
        strategy = ctx.strategy

        # Simulate: a trade was already booked earlier on day D (day_index=0).
        strategy._daily_count = {"canary": 1}
        strategy._last_day = 0

        midnight_ms = 1 * _DAY_MS  # start of day D+1 == close of the [23:55,00:00) bar
        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=midnight_ms)

        assert strategy._daily_count == {"canary": 1}, (
            "the midnight-close bar itself must still evaluate under the OLD "
            "day's counter — resetting here is one bar too early"
        )
        assert strategy._last_day == 0, "day index must not have flipped yet on this exact snapshot"

    def test_reset_lands_on_the_following_snapshot(self):
        """The reset must have landed by the time the NEXT (00:05) snapshot
        is fed — matching the replay, where by the time the 00:05 bar
        evaluates, on_trade_tick has already processed ticks past midnight."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-11",
        )
        strategy = ctx.strategy
        strategy._daily_count = {"canary": 1}
        strategy._last_day = 0

        midnight_ms = 1 * _DAY_MS
        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=midnight_ms)
        _feed_snapshot(ctx, _base_snapshot(), ts_event_ms=midnight_ms + 5 * 60 * 1_000)

        assert strategy._daily_count == {}, "counter must be reset by the 00:05 snapshot"
        assert strategy._last_day == 1, "day index must have flipped to day D+1 by now"
