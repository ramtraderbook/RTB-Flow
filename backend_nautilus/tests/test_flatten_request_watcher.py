"""Unit tests — flatten.request watcher (`_FlattenFileWatcherThread`,
paso8-real-execution-cockpit safety gap).

The FastAPI `POST /api/nautilus/live/flatten` endpoint writes a flatten-request
file (see `backend_nautilus/api/live_routes.py`), but until this watcher exists
nothing on the runner side ever consumes it — the panic button silently no-ops.
These tests exercise the watcher's `check_once()` poll body directly (no real
threads/sleeps, no Nautilus TradingNode construction), mirroring the mocking
style used in `test_reconcile_real_state.py` and the pure-helper testing style
used in `test_stop_file_cleanup.py`.
"""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import scripts.run_live_nautilus as runner


def _make_strategy(live_mode: bool = True, has_position: bool = False):
    """Minimal YAMLSignalStrategy stand-in exposing the fields the watcher reads."""
    calls = {"close_all_positions": []}

    def close_all_positions(instrument_id):
        calls["close_all_positions"].append(instrument_id)

    strategy = SimpleNamespace(
        _config=SimpleNamespace(live_mode=live_mode),
        _current_position=(object() if has_position else None),
        close_all_positions=close_all_positions,
        _calls=calls,
    )
    return strategy


def _make_node():
    """Minimal node stand-in: kernel.loop.call_soon_threadsafe(fn, *args) runs fn
    synchronously — good enough to prove scheduling happened without spinning a
    real event loop."""
    node = MagicMock()

    def call_soon_threadsafe(fn, *args):
        fn(*args)

    node.kernel.loop.call_soon_threadsafe.side_effect = call_soon_threadsafe
    return node


class TestFlattenTriggersOnce:
    """(a) presence of flatten.request triggers the flatten path exactly once and
    consumes the file."""

    def test_flatten_file_triggers_close_all_positions(self, tmp_path):
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        triggered = watcher.check_once()

        assert triggered is True
        assert strategy._calls["close_all_positions"] == ["BTCUSDT-PERP.BINANCE"]
        assert not flatten_file.exists(), "flatten-request file must be consumed (deleted)"

    def test_flatten_file_fires_exactly_once_across_repeated_polls(self, tmp_path):
        """A single POST /flatten must not re-trigger on subsequent poll ticks."""
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        first = watcher.check_once()
        second = watcher.check_once()  # file already consumed — must be a no-op now
        third = watcher.check_once()

        assert first is True
        assert second is False
        assert third is False
        assert strategy._calls["close_all_positions"] == ["BTCUSDT-PERP.BINANCE"]
        assert watcher.fired_count == 1

    def test_scheduling_uses_call_soon_threadsafe_not_direct_call(self, tmp_path):
        """close_all_positions must be scheduled on the event-loop thread (like
        node.stop() in the existing stop-file watcher), not invoked directly from
        the watcher's own daemon thread.

        JD round-1 fix F9: the scheduled callback is now a thin wrapper
        (`_run_flatten_and_capture`) around close_all_positions() so its
        outcome (success/exception) can be captured for the snapshot. We
        therefore assert the SAFETY property (scheduled via
        call_soon_threadsafe exactly once, never invoked directly from this
        thread) and its EFFECT (close_all_positions called with the right
        instrument), rather than exact callable identity.
        """
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        watcher.check_once()

        node.kernel.loop.call_soon_threadsafe.assert_called_once()
        scheduled_fn, scheduled_arg = node.kernel.loop.call_soon_threadsafe.call_args.args
        assert scheduled_fn == watcher._run_flatten_and_capture
        assert scheduled_arg == "BTCUSDT-PERP.BINANCE"
        assert strategy._calls["close_all_positions"] == ["BTCUSDT-PERP.BINANCE"]


class TestNodeKeepsRunning:
    """(b) the node keeps running (not shut down) — the flatten watcher never
    touches node.stop() or any shutdown-coordination primitive."""

    def test_check_once_never_calls_node_stop(self, tmp_path):
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        watcher.check_once()

        node.stop.assert_not_called()

    def test_watcher_stop_only_halts_polling_not_positions(self):
        """watcher.stop() (called from main()'s finally block) must only stop the
        poll loop — it must never itself submit a close/flatten action."""
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file="does-not-exist.request",
        )
        watcher.stop()

        assert strategy._calls["close_all_positions"] == []
        assert watcher._watcher_stop.is_set()


class TestNoOpWhenFlat:
    """(c) no-op when flat: no flatten-request file, or file present with no open
    position (still safely idempotent, distinct log path, but no crash)."""

    def test_no_flatten_file_is_a_clean_noop(self, tmp_path):
        strategy = _make_strategy(live_mode=True, has_position=False)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"  # never created

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        triggered = watcher.check_once()

        assert triggered is False
        assert strategy._calls["close_all_positions"] == []

    def test_flatten_file_present_but_no_open_position_still_consumes_and_calls_close(self, tmp_path):
        """When flat, close_all_positions() is still safe/idempotent to call, and
        the request file must still be consumed so it doesn't linger."""
        strategy = _make_strategy(live_mode=True, has_position=False)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        triggered = watcher.check_once()

        assert triggered is True
        assert strategy._calls["close_all_positions"] == ["BTCUSDT-PERP.BINANCE"]
        assert not flatten_file.exists()


class TestBacktestNoOp:
    """(d) backtest no-op: when the strategy's config.live_mode is not True, the
    watcher must refuse to act at all — defense-in-depth guard mirroring the
    live_mode checks used elsewhere (e.g. `_reconcile_real_state` mainnet lane,
    `close_all_positions` on_stop path in yaml_signal_strategy.py)."""

    def test_live_mode_false_never_calls_close_all_positions(self, tmp_path):
        strategy = _make_strategy(live_mode=False, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        triggered = watcher.check_once()

        assert triggered is False
        assert strategy._calls["close_all_positions"] == []
        node.kernel.loop.call_soon_threadsafe.assert_not_called()
        # Guard refuses to act — file is left untouched (never consumed either).
        assert flatten_file.exists()

    def test_missing_config_attribute_is_also_treated_as_non_live(self, tmp_path):
        """A strategy stand-in with no `_config` at all (e.g. a bare BacktestEngine
        strategy instance never wired for live) must not be flattened either."""
        strategy = SimpleNamespace(
            _current_position=object(),
            close_all_positions=lambda instrument_id: (_ for _ in ()).throw(
                AssertionError("close_all_positions must not be called")
            ),
        )
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        triggered = watcher.check_once()

        assert triggered is False
        assert flatten_file.exists()


class TestFlattenFilePathResolution:
    """Path resolution must exactly match backend_nautilus/api/live_routes.py's
    flatten-file writer (singleton vs per-session)."""

    def test_singleton_path_matches_live_routes_contract(self, tmp_path, monkeypatch):
        monkeypatch.setattr(runner, "PROJECT_ROOT", str(tmp_path))
        args = SimpleNamespace(session_id=None)
        path = runner._resolve_flatten_file(args)
        assert path == str(tmp_path / "logs" / "live_paper_flatten.request")

    def test_per_session_path_matches_live_routes_contract(self, tmp_path, monkeypatch):
        monkeypatch.setattr(runner, "PROJECT_ROOT", str(tmp_path))
        args = SimpleNamespace(session_id="my-session-1")
        path = runner._resolve_flatten_file(args)
        assert path == str(tmp_path / "logs" / "sessions" / "my-session-1" / "flatten.request")


class TestFailClosedSchedulingAndObservability:
    """JD round-1 fix F9: scheduling failures must be fail-closed (retryable,
    never silently consumed), and the outcome of a scheduled close must be
    captured (last_result/last_error) instead of being swallowed."""

    def test_scheduling_failure_leaves_file_in_place_and_not_fired(self, tmp_path):
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = MagicMock()
        node.kernel.loop.call_soon_threadsafe.side_effect = RuntimeError("loop closed")
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        triggered = watcher.check_once()

        assert triggered is False
        assert flatten_file.exists(), "file must be left in place for retry when scheduling fails"
        assert watcher.fired_count == 0
        assert strategy._calls["close_all_positions"] == []
        assert watcher.last_result == "schedule_failed"
        assert "loop closed" in watcher.last_error

    def test_close_all_positions_exception_is_captured_and_surfaced(self, tmp_path):
        """Scheduling itself succeeds (call_soon_threadsafe does not raise), so
        the file IS consumed and fired_count IS incremented per fire-once
        semantics — but the exception raised by close_all_positions() must be
        captured, not silently swallowed."""
        def _raising_close(instrument_id):
            raise RuntimeError("exchange rejected reduce-only order")

        strategy = _make_strategy(live_mode=True, has_position=True)
        strategy.close_all_positions = _raising_close
        node = _make_node()  # synchronous call_soon_threadsafe (runs fn immediately)
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        triggered = watcher.check_once()

        assert triggered is True
        assert not flatten_file.exists()
        assert watcher.fired_count == 1
        assert watcher.last_result == "error"
        assert "exchange rejected reduce-only order" in watcher.last_error

    def test_close_all_positions_success_is_pending_until_confirmed(self, tmp_path):
        """G10: a successfully SCHEDULED close is "pending" (submission is not
        confirmation) — it only flips to "ok" once _current_position is
        actually observed as None on a later poll tick."""
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        watcher.check_once()

        assert watcher.last_result == "pending"
        assert watcher.last_error is None

        # Venue fill confirmed on a later poll tick — strategy goes flat.
        strategy._current_position = None
        watcher.check_once()

        assert watcher.last_result == "ok"

    def test_success_after_failure_clears_last_error_and_failure_count(self, tmp_path):
        """NEW-5 (cockpit follow-up): a SUCCESSFUL flatten after a prior failure
        must reset both flatten_last_error (to None) and
        flatten_execution_failure_count (to 0) — otherwise a stale error would
        latch the cockpit's danger state forever even after the operator's
        next flatten actually succeeds."""
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )

        # First flatten: close_all_positions raises → last_error set, failure
        # count incremented.
        def _raising_close(instrument_id):
            raise RuntimeError("exchange rejected reduce-only order")

        strategy.close_all_positions = _raising_close
        flatten_file.write_text("flatten")
        watcher.check_once()

        assert watcher.last_result == "error"
        assert watcher.last_error == "exchange rejected reduce-only order"
        assert watcher.flatten_execution_failure_count == 1

        # Second flatten: close_all_positions now succeeds → both fields reset.
        def _succeeding_close(instrument_id):
            strategy._calls["close_all_positions"].append(instrument_id)

        strategy.close_all_positions = _succeeding_close
        flatten_file.write_text("flatten")
        watcher.check_once()

        assert watcher.last_result == "pending", (
            "G10: a scheduled close is pending until flat is actually observed"
        )
        assert watcher.last_error is None, (
            "flatten_last_error must be cleared by a subsequent successful flatten"
        )
        assert watcher.flatten_execution_failure_count == 0, (
            "flatten_execution_failure_count must reset to 0 on a successful flatten"
        )

        # Confirm the flatten on the next poll tick.
        strategy._current_position = None
        watcher.check_once()
        assert watcher.last_result == "ok"

    def test_flatten_file_reappearing_fires_again(self, tmp_path):
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        first = watcher.check_once()
        assert first is True
        assert not flatten_file.exists()

        # A new POST /flatten writes the file again.
        flatten_file.write_text("flatten")
        second = watcher.check_once()

        assert second is True
        assert watcher.fired_count == 2
        assert strategy._calls["close_all_positions"] == [
            "BTCUSDT-PERP.BINANCE", "BTCUSDT-PERP.BINANCE",
        ]


class TestG10TerminalConfirmation:
    """G10: last_result must go through pending -> ok (confirmed flat) or
    pending -> unconfirmed (timeout), never fabricate "ok" on mere submission."""

    def test_pending_confirmed_ok_on_later_tick(self, tmp_path):
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        watcher.check_once()
        assert watcher.last_result == "pending"
        assert watcher._pending_confirmation is True

        # No flatten-file this tick, but the pending confirmation must still
        # be polled (check_once must not require a fresh flatten-file to
        # resolve a previously-scheduled pending flatten).
        strategy._current_position = None
        triggered = watcher.check_once()

        assert triggered is False  # no NEW flatten was scheduled this tick
        assert watcher.last_result == "ok"
        assert watcher._pending_confirmation is False

    def test_pending_times_out_to_unconfirmed(self, tmp_path, monkeypatch):
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        watcher.confirm_timeout_s = 5.0
        watcher.check_once()
        assert watcher.last_result == "pending"

        # Simulate the confirmation deadline having passed without the
        # position ever going flat (strategy._current_position stays set).
        watcher._pending_since = time.time() - 6.0
        watcher.check_once()

        assert watcher.last_result == "unconfirmed"
        assert watcher._pending_confirmation is False

    def test_scheduling_failure_never_enters_pending_state(self, tmp_path):
        """A synchronous scheduling failure is known immediately — it must
        report "error" directly, never "pending"."""
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = MagicMock()
        node.kernel.loop.call_soon_threadsafe.side_effect = RuntimeError("loop closed")
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        watcher.check_once()

        assert watcher.last_result == "schedule_failed"
        assert watcher._pending_confirmation is False

    def test_close_all_positions_exception_reports_error_not_pending(self, tmp_path):
        """A synchronous exception from close_all_positions() is known at
        submission time — it must report "error" directly, never "pending"."""
        def _raising_close(instrument_id):
            raise RuntimeError("exchange rejected reduce-only order")

        strategy = _make_strategy(live_mode=True, has_position=True)
        strategy.close_all_positions = _raising_close
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        watcher.check_once()

        assert watcher.last_result == "error"
        assert watcher._pending_confirmation is False
