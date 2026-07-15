"""Unit tests — stale-position defensive flatten watchdog (G3/G5,
`_StalePositionWatchdogThread`).

Audit context: in live, native venue-resting SL/TP brackets are disabled
(_native_bracket_exits pinned False when live_mode). All exits run only
inside on_bar (5m). TradeTicks and 5m bars ride the SAME market-data WS, so
a full WS gap stops bar events too — on_bar never re-evaluates SL/max_hold,
and an open position runs unmanaged for the gap's duration. This watchdog
periodically checks aggTrade staleness and force-flattens the position if it
stays open past a threshold.

Staleness age (JD R2, F-A4): measured in the WATCHDOG's OWN wall-clock domain
(this script is off the fidelity no-wall-clock scan path), never
`wall_now − exchange_ts`. The watchdog reads the exchange ts of the last
aggTrade touch (freshness.last_touch_ms, wall-clock-free) and, whenever it
ADVANCES, stamps the current wall time; the age is `wall_now − that stamp`, so
a local-clock offset cancels. Tests prime that wall reference via
`_primed_watchdog` (the feed last advanced to `agg_ts_ms` at wall
`agg_ts_ms/1000`), then mock `time.time()` forward to age it.

Mirrors the mocking style of test_flatten_request_watcher.py — no real
threads/sleeps, no Nautilus TradingNode construction.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.signals.freshness import FreshnessTracker


def _make_strategy(
    live_mode: bool = True,
    has_position: bool = False,
    freshness_tracker=None,
    pending_entry=None,
):
    calls = {"close_all_positions": [], "cancel_pending_native_entry": 0}

    def close_all_positions(instrument_id):
        calls["close_all_positions"].append(instrument_id)

    def cancel_pending_native_entry():
        calls["cancel_pending_native_entry"] += 1
        return True

    strategy = SimpleNamespace(
        _config=SimpleNamespace(live_mode=live_mode),
        _current_position=(object() if has_position else None),
        _pending_native_entry=pending_entry,
        _freshness_tracker=freshness_tracker,
        close_all_positions=close_all_positions,
        cancel_pending_native_entry=cancel_pending_native_entry,
        _calls=calls,
    )
    return strategy


def _make_node():
    """kernel.loop.call_soon_threadsafe(fn, *args) runs fn synchronously."""
    node = MagicMock()

    def call_soon_threadsafe(fn, *args):
        fn(*args)

    node.kernel.loop.call_soon_threadsafe.side_effect = call_soon_threadsafe
    return node


def _watchdog(node, strategy, *, threshold=120.0):
    return runner._StalePositionWatchdogThread(
        node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", stale_threshold_s=threshold,
    )


def _primed_watchdog(node, strategy, ft, agg_ts_ms, *, threshold=120.0):
    """Construct the watchdog and PRIME its wall-advance reference: the aggTrade
    feed last ADVANCED to `agg_ts_ms` at wall time `agg_ts_ms/1000`. A later
    `check_once()` with `time.time()` mocked to `agg_ts_ms/1000 + delta` then
    measures a staleness age of exactly `delta` seconds (the feed has not
    advanced since). Requires a real touch so `last_touch_ms('aggTrade')` is
    non-None (else the watchdog no-ops)."""
    ft.touch("aggTrade", agg_ts_ms)
    wd = _watchdog(node, strategy, threshold=threshold)
    wd._last_seen_agg_ts = agg_ts_ms
    wd._last_agg_advance_wall_ms = agg_ts_ms
    return wd


class TestFiresOnlyWhenLiveStaleAndOpen:
    def test_fires_when_position_open_and_critically_stale(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 121.0  # 121s later, wall-clock
            triggered = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert triggered is True
        assert strategy._calls["close_all_positions"] == ["BTCUSDT-PERP.BINANCE"]
        assert watchdog.fired_count == 1
        # G1: a successful SUBMISSION is "pending", not "ok" — the position is
        # still open (the sync test node ran close_all_positions but the stub
        # never flips _current_position), so confirmation is still outstanding.
        assert watchdog.last_result == "pending"
        assert watchdog._flatten_in_flight is True

    def test_does_not_fire_before_threshold(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            # 60s later — stale enough to already trip the 30s HOLD gate but
            # well under the 120s force-flatten threshold (brief gap).
            _time.time = lambda: (t0_ms / 1000.0) + 60.0
            triggered = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert triggered is False
        assert strategy._calls["close_all_positions"] == []

    def test_fresh_feed_advance_resets_the_age(self):
        """The staleness age is measured since the feed LAST ADVANCED. A new
        aggTrade tick (exchange ts advances) between polls resets the age → a
        healthy, actively-updating feed never force-flattens."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            # 121s later BUT a fresh tick just arrived (exchange ts advanced) →
            # the watchdog observes the advance this poll and resets the age to 0.
            ft.touch("aggTrade", t0_ms + 121_000.0)
            _time.time = lambda: (t0_ms / 1000.0) + 121.0
            triggered = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert triggered is False
        assert watchdog.last_stale_age_s == pytest.approx(0.0, abs=0.5)
        assert strategy._calls["close_all_positions"] == []

    def test_no_op_when_flat(self):
        ft = FreshnessTracker()
        # A tick exists but there is no position to protect.
        ft.touch("aggTrade", 1_000_000_000.0)
        strategy = _make_strategy(live_mode=True, has_position=False, freshness_tracker=ft)
        node = _make_node()
        watchdog = _watchdog(node, strategy)

        triggered = watchdog.check_once()

        assert triggered is False
        assert strategy._calls["close_all_positions"] == []

    def test_no_op_when_never_touched_even_with_open_position(self):
        """Never-touched aggTrade (last_touch_ms None) must not fire — no signal
        to compare against yet (e.g. right at boot before the first tick)."""
        ft = FreshnessTracker()
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = _make_node()
        watchdog = _watchdog(node, strategy)

        triggered = watchdog.check_once()

        assert triggered is False
        assert strategy._calls["close_all_positions"] == []


class TestIdempotent:
    def test_does_not_refire_while_still_stale_and_in_flight(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 121.0
            first = watchdog.check_once()
            second = watchdog.check_once()
            third = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert first is True
        assert second is False
        assert third is False
        assert watchdog.fired_count == 1
        assert strategy._calls["close_all_positions"] == ["BTCUSDT-PERP.BINANCE"]

    def test_rearms_after_position_goes_flat(self):
        """Once the position is observed flat, a NEW stale position later can
        trigger a fresh defensive flatten."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 121.0
            first = watchdog.check_once()
            assert first is True

            # Position confirmed flat.
            strategy._current_position = None
            flat_check = watchdog.check_once()
            assert flat_check is False

            # A brand-new position opens and also goes stale (feed still frozen).
            strategy._current_position = object()
            second = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert second is True
        assert watchdog.fired_count == 2


class TestClockSkewImmunity:
    def test_age_is_wall_vs_wall_not_exchange_ts(self):
        """JD R2 (F-A4): the age is measured in the watchdog's wall-clock domain
        (wall_now − wall-of-last-advance), NOT `wall_now − exchange_ts`. A wildly
        OLD exchange ts on the last touch, while the feed advanced only moments
        ago in wall time, must NOT fire — proving a local-clock offset vs
        exchange time can't spuriously force-flatten a healthy position."""
        ft = FreshnessTracker()
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = _make_node()

        import time as _time
        now_ms = _time.time() * 1000.0
        # Exchange ts of the last touch is ancient (would look ~1000s stale under
        # the old wall_now − exchange_ts math)...
        ancient_exchange_ts = now_ms - 1_000_000.0
        ft.touch("aggTrade", ancient_exchange_ts)
        watchdog = _watchdog(node, strategy)
        # ...but in the WALL domain the feed last advanced only 5s ago.
        watchdog._last_seen_agg_ts = ancient_exchange_ts
        watchdog._last_agg_advance_wall_ms = now_ms - 5_000.0

        assert watchdog.check_once() is False
        assert watchdog.fired_count == 0


class TestRetryOnFlattenError:
    def test_flatten_exception_clears_in_flight_guard_for_retry(self):
        """JD R2 (F-A2): if close_all_positions() RAISES (plausible during the
        very connectivity incident that made aggTrade stale), the position may
        still be OPEN — _run_flatten_and_capture must clear the in-flight guard
        so the watchdog RETRIES on the next poll instead of latching disarmed
        forever (which would leave the position unmanaged, the exact failure
        this watchdog exists to prevent).

        NOTE: in production `call_soon_threadsafe` dispatches
        `_run_flatten_and_capture` ASYNCHRONOUSLY — it runs AFTER check_once has
        already set `_flatten_in_flight=True` — so the guard-clear here is the
        durable post-condition. We exercise `_run_flatten_and_capture` directly
        (rather than through the synchronous test node) to model that ordering
        faithfully."""
        strategy = _make_strategy(live_mode=True, has_position=True)

        def _boom(*_a, **_k):
            raise RuntimeError("venue unreachable")
        strategy.close_all_positions = _boom  # type: ignore[assignment]
        node = _make_node()
        watchdog = _watchdog(node, strategy)

        # Simulate the post-schedule state check_once leaves behind.
        watchdog._flatten_in_flight = True
        watchdog._run_flatten_and_capture("BTCUSDT-PERP.BINANCE")

        assert watchdog.last_result == "error"
        assert watchdog.last_error is not None
        assert watchdog.flatten_error_count == 1
        # The guard is cleared → the next poll can retry while still stale+open.
        assert watchdog._flatten_in_flight is False

        # A successful SUBMISSION is now "pending" (G1) and does NOT clear the
        # guard — it stays armed to avoid spamming while confirmation is
        # outstanding; the guard is released only when the position is observed
        # flat (→ "ok") or the confirmation times out (→ "unconfirmed", re-arm).
        strategy.close_all_positions = lambda *_a, **_k: None  # type: ignore[assignment]
        watchdog._flatten_in_flight = True
        watchdog._run_flatten_and_capture("BTCUSDT-PERP.BINANCE")
        assert watchdog.last_result == "pending"
        assert watchdog._flatten_in_flight is True
        assert watchdog._pending_confirmation is True


class TestConfirmTimeout:
    def test_pending_confirmed_ok_when_position_goes_flat(self):
        """G1: a PENDING flatten flips to 'ok' and releases the guard once the
        position is observed flat on a later poll."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 121.0
            assert watchdog.check_once() is True          # fires → pending
            assert watchdog.last_result == "pending"
            # Position becomes flat → next poll confirms.
            strategy._current_position = None
            assert watchdog.check_once() is False
            assert watchdog.last_result == "ok"
            assert watchdog._flatten_in_flight is False
            assert watchdog._pending_confirmation is False
        finally:
            _time.time = _orig_time

    def test_pending_times_out_and_re_fires(self):
        """G1: if a submitted flatten is never confirmed flat within
        confirm_timeout_s, the watchdog marks it 'unconfirmed', re-arms, and
        RE-FIRES the defensive close on the next poll (position still open+stale)."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)
        watchdog.confirm_timeout_s = 30.0

        import time as _time
        _orig_time = _time.time
        try:
            # t0+121s: fires → pending (submission "succeeds" but position never
            # goes flat — the exec channel is dead in the same outage).
            _time.time = lambda: (t0_ms / 1000.0) + 121.0
            assert watchdog.check_once() is True
            assert watchdog.last_result == "pending"
            assert watchdog.fired_count == 1
            # t0+121+31s: past the 30s confirm timeout, still open → unconfirmed,
            # guard cleared, and this same poll re-fires (age still > threshold).
            _time.time = lambda: (t0_ms / 1000.0) + 121.0 + 31.0
            assert watchdog.check_once() is True
            assert watchdog.flatten_unconfirmed_count == 1
            assert watchdog.fired_count == 2   # RE-FIRED, not latched off
        finally:
            _time.time = _orig_time


class TestNonFiniteThresholdGuard:
    def test_inf_and_nan_env_fall_back_to_default(self, monkeypatch):
        """G9: a non-finite RTB_STALE_POSITION_FLATTEN_S must not silently
        DISABLE the watchdog (inf → age>inf always False; nan → all comparisons
        False). Both fall back to the documented default."""
        for bad in ("inf", "-inf", "nan", "Infinity"):
            monkeypatch.setenv("RTB_STALE_POSITION_FLATTEN_S", bad)
            assert (
                runner._resolve_stale_position_flatten_s()
                == runner._DEFAULT_STALE_POSITION_FLATTEN_S
            ), f"{bad!r} must fall back to the default, not disable the watchdog"


class TestInertInBacktest:
    def test_live_mode_false_never_fires(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(live_mode=False, has_position=True, freshness_tracker=ft)
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 999.0
            triggered = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert triggered is False
        assert strategy._calls["close_all_positions"] == []
        node.kernel.loop.call_soon_threadsafe.assert_not_called()

    def test_no_freshness_tracker_never_fires(self):
        """A backtest-style strategy stand-in (freshness_tracker=None, matching
        the real invariant `freshness_tracker=None` whenever live_mode=False)
        must never fire even if somehow constructed with live_mode=True."""
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=None)
        node = _make_node()
        watchdog = _watchdog(node, strategy)

        triggered = watchdog.check_once()

        assert triggered is False
        assert strategy._calls["close_all_positions"] == []

    def test_missing_config_attribute_is_also_treated_as_non_live(self):
        strategy = SimpleNamespace(
            _current_position=object(),
            _freshness_tracker=FreshnessTracker(),
            close_all_positions=lambda instrument_id: (_ for _ in ()).throw(
                AssertionError("close_all_positions must not be called")
            ),
        )
        node = _make_node()
        watchdog = _watchdog(node, strategy)

        triggered = watchdog.check_once()

        assert triggered is False


class TestObservability:
    def test_last_stale_age_s_recorded(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 45.0
            watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert watchdog.last_stale_age_s == pytest.approx(45.0, abs=0.5)

    def test_scheduling_failure_is_fail_closed_and_retryable(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(live_mode=True, has_position=True, freshness_tracker=ft)
        node = MagicMock()
        node.kernel.loop.call_soon_threadsafe.side_effect = RuntimeError("loop closed")
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 121.0
            triggered = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert triggered is False
        assert watchdog.fired_count == 0
        assert watchdog.last_result == "schedule_failed"
        assert watchdog._flatten_in_flight is False, "must remain retryable, not stuck in-flight"


class TestEnvOverride:
    def test_default_threshold_used_when_no_override(self, monkeypatch):
        monkeypatch.delenv("RTB_STALE_POSITION_FLATTEN_S", raising=False)
        assert runner._resolve_stale_position_flatten_s() == runner._DEFAULT_STALE_POSITION_FLATTEN_S

    def test_env_override_applied(self, monkeypatch):
        monkeypatch.setenv("RTB_STALE_POSITION_FLATTEN_S", "45.0")
        assert runner._resolve_stale_position_flatten_s() == 45.0

    def test_invalid_env_override_falls_back_to_default(self, monkeypatch):
        monkeypatch.setenv("RTB_STALE_POSITION_FLATTEN_S", "not-a-number")
        assert runner._resolve_stale_position_flatten_s() == runner._DEFAULT_STALE_POSITION_FLATTEN_S

    def test_non_positive_env_override_falls_back_to_default(self, monkeypatch):
        monkeypatch.setenv("RTB_STALE_POSITION_FLATTEN_S", "0")
        assert runner._resolve_stale_position_flatten_s() == runner._DEFAULT_STALE_POSITION_FLATTEN_S


class TestG4StalePendingEntryCancel:
    """G4 (JD RONDA 2 re-audit): a stuck in-flight ENTRY order (submitted just
    before/during a WS gap, not yet confirmed filled) is defensively CANCELLED
    when aggTrade goes critically stale — rather than flattening a phantom
    position (there is no confirmed fill yet) or letting the order fill blind.

    `_pending_native_entry is not None` is the discriminator (NOT
    `_current_position`, which the real strategy sets optimistically at submit
    time — see `check_once`'s comment) so these tests set `has_position=False`
    and `pending_entry={...}` to model "order submitted, no confirmed fill yet"
    the same way a lightweight test double would."""

    def test_cancels_stuck_pending_entry_when_stale_and_no_position(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(
            live_mode=True,
            has_position=False,
            freshness_tracker=ft,
            pending_entry={"strategy_name": "momentum_long", "client_order_id": "O-1"},
        )
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 121.0
            triggered = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert triggered is True
        assert strategy._calls["cancel_pending_native_entry"] == 1
        assert strategy._calls["close_all_positions"] == [], (
            "must cancel the in-flight entry, never flatten a phantom position"
        )
        assert watchdog.entry_cancel_fired_count == 1
        assert watchdog._entry_cancel_in_flight is True

    def test_does_not_fire_before_threshold(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(
            live_mode=True, has_position=False, freshness_tracker=ft,
            pending_entry={"client_order_id": "O-1"},
        )
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 60.0
            triggered = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert triggered is False
        assert strategy._calls["cancel_pending_native_entry"] == 0

    def test_idempotent_does_not_spam_cancel(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(
            live_mode=True, has_position=False, freshness_tracker=ft,
            pending_entry={"client_order_id": "O-1"},
        )
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 121.0
            first = watchdog.check_once()
            second = watchdog.check_once()
            third = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert first is True
        assert second is False
        assert third is False
        assert strategy._calls["cancel_pending_native_entry"] == 1

    def test_rearms_once_pending_entry_resolves(self):
        """Once the entry resolves (fill/rollback → _pending_native_entry
        cleared), a NEW stuck entry later can trigger a fresh defensive
        cancel."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(
            live_mode=True, has_position=False, freshness_tracker=ft,
            pending_entry={"client_order_id": "O-1"},
        )
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 121.0
            first = watchdog.check_once()
            assert first is True

            # Entry resolved (rollback/fill cleared the pending dict).
            strategy._pending_native_entry = None
            flat_check = watchdog.check_once()
            assert flat_check is False

            # A brand-new entry is submitted and also goes stale (feed frozen).
            strategy._pending_native_entry = {"client_order_id": "O-2"}
            second = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert second is True
        assert watchdog.entry_cancel_fired_count == 2

    def test_inert_in_backtest_no_live_mode(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(
            live_mode=False, has_position=False, freshness_tracker=ft,
            pending_entry={"client_order_id": "O-1"},
        )
        node = _make_node()
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 999.0
            triggered = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert triggered is False
        assert strategy._calls["cancel_pending_native_entry"] == 0

    def test_inert_when_no_freshness_tracker(self):
        """Backtest-style strategy stand-in: freshness_tracker=None (matching
        the real invariant whenever live_mode=False) must never fire even if
        somehow constructed with live_mode=True."""
        strategy = _make_strategy(
            live_mode=True, has_position=False, freshness_tracker=None,
            pending_entry={"client_order_id": "O-1"},
        )
        node = _make_node()
        watchdog = _watchdog(node, strategy)

        triggered = watchdog.check_once()

        assert triggered is False
        assert strategy._calls["cancel_pending_native_entry"] == 0

    def test_scheduling_failure_is_fail_closed_and_retryable(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        strategy = _make_strategy(
            live_mode=True, has_position=False, freshness_tracker=ft,
            pending_entry={"client_order_id": "O-1"},
        )
        node = MagicMock()
        node.kernel.loop.call_soon_threadsafe.side_effect = RuntimeError("loop closed")
        watchdog = _primed_watchdog(node, strategy, ft, t0_ms)

        import time as _time
        _orig_time = _time.time
        try:
            _time.time = lambda: (t0_ms / 1000.0) + 121.0
            triggered = watchdog.check_once()
        finally:
            _time.time = _orig_time

        assert triggered is False
        assert watchdog.entry_cancel_fired_count == 0
        assert watchdog.last_result == "schedule_failed"
        assert watchdog._entry_cancel_in_flight is False, "must remain retryable"


class TestG4EntryCancelRetry:
    """WU-F fix (JD RONDA 2 re-audit): the entry-cancel branch must retry when
    the cancel did not actually submit (cancel_pending_native_entry() returned
    False, e.g. cancel_order() raised) — mirroring the flatten branch's
    exception-retry. Exercised via _run_entry_cancel_and_capture DIRECTLY to
    model the async dispatch ordering (the wrapper runs AFTER check_once has
    already set _entry_cancel_in_flight=True)."""

    def test_noop_return_clears_guard_for_retry(self):
        strategy = _make_strategy(live_mode=True, pending_entry={"client_order_id": "O-1"})
        strategy.cancel_pending_native_entry = lambda: False  # did not submit
        watchdog = _watchdog(_make_node(), strategy)
        watchdog._entry_cancel_in_flight = True  # post-schedule state
        watchdog._run_entry_cancel_and_capture()
        assert watchdog._entry_cancel_in_flight is False  # re-armed → retry
        assert watchdog.last_result == "entry_cancel_noop"

    def test_submitted_keeps_guard_armed(self):
        strategy = _make_strategy(live_mode=True, pending_entry={"client_order_id": "O-1"})
        strategy.cancel_pending_native_entry = lambda: True  # submitted
        watchdog = _watchdog(_make_node(), strategy)
        watchdog._entry_cancel_in_flight = True
        watchdog._run_entry_cancel_and_capture()
        assert watchdog._entry_cancel_in_flight is True  # awaiting confirmation
        assert watchdog.last_result == "entry_cancel_pending"

    def test_raise_clears_guard_and_counts(self):
        strategy = _make_strategy(live_mode=True, pending_entry={"client_order_id": "O-1"})
        def _boom():
            raise RuntimeError("venue unreachable")
        strategy.cancel_pending_native_entry = _boom
        watchdog = _watchdog(_make_node(), strategy)
        watchdog._entry_cancel_in_flight = True
        watchdog._run_entry_cancel_and_capture()
        assert watchdog._entry_cancel_in_flight is False  # re-armed → retry
        assert watchdog.entry_cancel_error_count == 1
