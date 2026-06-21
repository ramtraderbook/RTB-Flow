"""Regression: cache evaluator must use the LIVE close, not the frozen one.

Root cause (fixed in nautilus_cache_evaluator._feed_snapshot): the cached
snapshot's bare `ohlcv_close` is one 5m bar STALE because BarSnapshotActor.on_bar
captures the registry BEFORE OHLCVActor.on_trade_tick republishes ohlcv_close
(ohlcv_actor.py:112-127). `ohlcv_5m_close` is published every tick and is correct
in the SAME snapshot. Before the fix, every cache trade entered at a frozen price
→ garbage PnL/WR. These tests assert the entry/exit price the strategy sees is the
live `ohlcv_5m_close`, not the stale `ohlcv_close`.

Fast unit tests driving _feed_snapshot with minimal fakes — no engine, no replay.
"""

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    StrategyContext,
    _feed_snapshot,
)

# A frozen snapshot value (the bug) vs the live per-tick close (the truth).
_FROZEN_CLOSE = 68_394.1
_LIVE_CLOSE = 68_592.42


class _WorkingRegistry:
    def __init__(self):
        self._v: dict = {}

    def set(self, key, value):
        self._v[key] = value

    def get(self, key):
        return self._v.get(key)


class _NoPositionStrategy:
    def __init__(self):
        self._sim = None
        self._current_position = None
        self._last_eval_ms = 0.0
        self._strategy_name = "test_strat"
        self.evaluated = 0

    def _maybe_daily_reset(self, ts_ms):
        pass

    def _evaluate(self, ts_ms):
        self.evaluated += 1


class _PositionStrategy:
    """Holds a position and records every price the exit path feeds it."""

    def __init__(self):
        self._sim = self  # acts as its own price sink
        self._current_position = object()
        self._last_eval_ms = 0.0
        self._strategy_name = "test_strat"
        self.prices_seen: list[float] = []

    def _maybe_daily_reset(self, ts_ms):
        pass

    def on_price_update(self, price, ts_ms):
        self.prices_seen.append(price)

    def _check_exit_at_price(self, price, ts_ms):
        return False  # never exit → see all three (low, high, close) prices

    def _evaluate(self, ts_ms):
        pass


def _snapshot():
    """Snapshot mirroring the bug: frozen ohlcv_close, correct live 5m keys."""
    return {
        "ohlcv_close": _FROZEN_CLOSE,        # stale snapshot value (the bug)
        "ohlcv_5m_close": _LIVE_CLOSE,       # live, correct close
        "ohlcv_5m_high": _LIVE_CLOSE + 10.0,
        "ohlcv_5m_low": _LIVE_CLOSE - 10.0,
    }


def test_entry_price_uses_live_close_not_frozen():
    ctx = StrategyContext(registry=_WorkingRegistry(), bridge=None, strategy=_NoPositionStrategy())
    _feed_snapshot(ctx, _snapshot(), 1_710_000_000_000)
    # _get_current_price() reads registry["ohlcv_close"]; it must be the live close.
    assert ctx.registry.get("ohlcv_close") == _LIVE_CLOSE
    assert ctx.registry.get("ohlcv_close") != _FROZEN_CLOSE


def test_exit_path_uses_live_close_not_frozen():
    strat = _PositionStrategy()
    ctx = StrategyContext(registry=_WorkingRegistry(), bridge=None, strategy=strat)
    _feed_snapshot(ctx, _snapshot(), 1_710_000_000_000)
    # Exit path walks (seg_low, seg_high, seg_close); seg_close must be live.
    assert _LIVE_CLOSE in strat.prices_seen
    assert _FROZEN_CLOSE not in strat.prices_seen


def test_falls_back_to_snapshot_close_when_5m_missing():
    # When ohlcv_5m_close is absent, behaviour falls back to the snapshot close
    # (old behaviour preserved — no crash, no regression for legacy snapshots).
    ctx = StrategyContext(registry=_WorkingRegistry(), bridge=None, strategy=_NoPositionStrategy())
    _feed_snapshot(ctx, {"ohlcv_close": _FROZEN_CLOSE}, 1_710_000_000_000)
    assert ctx.registry.get("ohlcv_close") == _FROZEN_CLOSE


def test_invalid_5m_close_falls_back_to_snapshot_close():
    # A non-positive / non-numeric 5m close must not be used as the price.
    ctx = StrategyContext(registry=_WorkingRegistry(), bridge=None, strategy=_NoPositionStrategy())
    snap = {"ohlcv_close": _FROZEN_CLOSE, "ohlcv_5m_close": 0.0}
    _feed_snapshot(ctx, snap, 1_710_000_000_000)
    assert ctx.registry.get("ohlcv_close") == _FROZEN_CLOSE
