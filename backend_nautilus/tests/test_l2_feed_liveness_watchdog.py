"""Unit tests — raw-L2 live feed liveness watchdog (`_L2FeedLivenessWatchdogThread`,
deferred-safe fix #1).

Context: `LiveL2FeedThread._main` (backend_nautilus/live/live_l2_feed.py) already
retries WS session errors internally via its own exponential-backoff reconnect
loop, but an exception that escapes THAT loop propagates to `LiveL2FeedThread.
run()`'s outer try/except, which logs it and lets the THREAD DIE — nothing in
`scripts/run_live_nautilus.py::main()` ever re-checked `is_alive()` before this
fix, so `LayeringActor` would silently stop receiving raw-L2 snapshots for the
rest of the live session with zero operator signal.

These tests exercise the watchdog's `check_once()` poll body directly (no real
threads/sleeps, no Nautilus TradingNode construction) — mirrors the mocking
style used in `test_flatten_request_watcher.py`/`test_stale_position_watchdog.py`.
"""
from __future__ import annotations

import logging

import scripts.run_live_nautilus as runner


def _watchdog(*, is_alive: bool, restart_calls: list, raise_on_restart: bool = False,
              should_stop: bool = False):
    def _is_alive_fn():
        return is_alive

    def _restart_fn():
        restart_calls.append(1)
        if raise_on_restart:
            raise RuntimeError("restart boom")

    return runner._L2FeedLivenessWatchdogThread(
        is_alive_fn=_is_alive_fn,
        restart_fn=_restart_fn,
        should_stop_fn=(lambda: should_stop),
    )


class TestNoOpWhenAlive:
    def test_check_once_returns_false_and_never_restarts_when_alive(self):
        restart_calls: list = []
        wd = _watchdog(is_alive=True, restart_calls=restart_calls)

        result = wd.check_once()

        assert result is False
        assert restart_calls == []
        assert wd.death_detected_count == 0
        assert wd.restart_ok_count == 0


class TestFiresLoudErrorAndRestartsOnDeath:
    def test_check_once_detects_death_logs_error_and_restarts(self, caplog):
        restart_calls: list = []
        wd = _watchdog(is_alive=False, restart_calls=restart_calls)

        with caplog.at_level(logging.ERROR, logger="live.l2_feed_watchdog"):
            result = wd.check_once()

        assert result is True
        assert restart_calls == [1]
        assert wd.death_detected_count == 1
        assert wd.restart_ok_count == 1
        assert wd.restart_error_count == 0
        assert any(
            "DEAD" in r.getMessage() and "LiveL2FeedThread" in r.getMessage()
            for r in caplog.records
        ), "an unexpected feed death must emit a loud ERROR naming LiveL2FeedThread"

    def test_restart_failure_is_logged_and_never_raises(self, caplog):
        """A restart_fn exception must never propagate out of check_once() —
        every other live-only watcher in this module follows the same
        never-crash-the-process discipline."""
        restart_calls: list = []
        wd = _watchdog(is_alive=False, restart_calls=restart_calls, raise_on_restart=True)

        with caplog.at_level(logging.ERROR, logger="live.l2_feed_watchdog"):
            result = wd.check_once()  # must not raise

        assert result is True
        assert restart_calls == [1]
        assert wd.death_detected_count == 1
        assert wd.restart_ok_count == 0
        assert wd.restart_error_count == 1
        assert any(
            "restart FAILED" in r.getMessage() or "FAILED" in r.getMessage()
            for r in caplog.records
        ), "a restart failure must also be surfaced loudly"


class TestShouldStopGuard:
    def test_no_death_check_once_shutdown_requested(self):
        """While shutdown is already in progress, a dead feed thread is
        expected (it was told to stop) — must not fire a false-positive
        ERROR or attempt a restart."""
        restart_calls: list = []
        wd = _watchdog(is_alive=False, restart_calls=restart_calls, should_stop=True)

        result = wd.check_once()

        assert result is False
        assert restart_calls == []
        assert wd.death_detected_count == 0


class TestThreadIdentity:
    def test_thread_is_daemon_with_expected_name(self):
        wd = _watchdog(is_alive=True, restart_calls=[])
        assert wd.daemon is True
        assert wd.name == "L2FeedLivenessWatchdog"
