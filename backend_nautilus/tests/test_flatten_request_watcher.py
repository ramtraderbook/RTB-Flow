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
        the watcher's own daemon thread."""
        strategy = _make_strategy(live_mode=True, has_position=True)
        node = _make_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        watcher.check_once()

        node.kernel.loop.call_soon_threadsafe.assert_called_once_with(
            strategy.close_all_positions, "BTCUSDT-PERP.BINANCE"
        )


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
