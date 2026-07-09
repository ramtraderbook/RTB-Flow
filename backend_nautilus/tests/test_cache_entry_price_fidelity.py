"""Regression: cache evaluator must use the correct just-closed price.

History: the original bug was that `ohlcv_close` was never published in
OHLCVActor.on_bar, only republished one tick later in on_trade_tick — so any
snapshot captured at on_bar time (BarSnapshotActor) carried a value one 5m bar
STALE. The SOURCE was fixed in OHLCVActor.on_bar (see ohlcv_actor.py): it now
publishes ohlcv_close from the just-closed bar directly, before
BarSnapshotActor captures the registry in the same dispatch cycle. As a result
`ohlcv_close` in a snapshot is now the correct just-closed price and is
preferred; `ohlcv_5m_close` remains a defensive fallback only (see
_feed_snapshot in nautilus_cache_evaluator.py).

These tests assert _feed_snapshot prefers a valid `ohlcv_close`, and falls back
to `ohlcv_5m_close` only when `ohlcv_close` is missing/invalid — never the
other way around (no more silent preference for a tick-published key over the
bar-published one, which would mask the source fix and reintroduce confusion).

Fast unit tests driving _feed_snapshot with minimal fakes — no engine, no replay.
"""

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    StrategyContext,
    _feed_snapshot,
)

# Two distinct numeric values used to prove which key _feed_snapshot picks.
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

    def _check_exit_at_price(self, price, ts_ms, skip_condition_exits=False):
        # skip_condition_exits added by the #212 C2 cache-lane debias (True on the
        # seg_low/seg_high passes, False on seg_close); this stub never exits, so it
        # still observes all three prices regardless.
        return False  # never exit → see all three (low, high, close) prices

    def _evaluate(self, ts_ms):
        pass


def _snapshot():
    """Post-source-fix snapshot: ohlcv_close is the correct just-closed price;
    ohlcv_5m_close differs only to prove which key _feed_snapshot picks."""
    return {
        "ohlcv_close": _LIVE_CLOSE,           # bar-published, now correct (preferred)
        "ohlcv_5m_close": _FROZEN_CLOSE,      # fallback-only key, deliberately different
        "ohlcv_5m_high": _LIVE_CLOSE + 10.0,
        "ohlcv_5m_low": _LIVE_CLOSE - 10.0,
    }


def test_entry_price_prefers_valid_ohlcv_close():
    ctx = StrategyContext(registry=_WorkingRegistry(), bridge=None, strategy=_NoPositionStrategy())
    _feed_snapshot(ctx, _snapshot(), 1_710_000_000_000)
    # _get_current_price() reads registry["ohlcv_close"]; the bar-published value
    # (now correct after the source fix) must win over the fallback-only key.
    assert ctx.registry.get("ohlcv_close") == _LIVE_CLOSE
    assert ctx.registry.get("ohlcv_close") != _FROZEN_CLOSE


def test_exit_path_uses_preferred_close():
    strat = _PositionStrategy()
    ctx = StrategyContext(registry=_WorkingRegistry(), bridge=None, strategy=strat)
    _feed_snapshot(ctx, _snapshot(), 1_710_000_000_000)
    # Exit path walks (seg_low, seg_high, seg_close); seg_close must be the
    # preferred (bar-published) value, not the fallback-only key.
    assert _LIVE_CLOSE in strat.prices_seen
    assert _FROZEN_CLOSE not in strat.prices_seen


def test_falls_back_to_5m_close_when_ohlcv_close_missing():
    # When ohlcv_close is absent (e.g. legacy cache artifact built before the
    # source fix shipped, or a snapshot before any bar has closed), fall back
    # to ohlcv_5m_close — no crash, no regression for legacy snapshots.
    ctx = StrategyContext(registry=_WorkingRegistry(), bridge=None, strategy=_NoPositionStrategy())
    _feed_snapshot(ctx, {"ohlcv_5m_close": _LIVE_CLOSE}, 1_710_000_000_000)
    assert ctx.registry.get("ohlcv_close") == _LIVE_CLOSE


def test_invalid_ohlcv_close_falls_back_to_5m_close():
    # A non-positive / non-numeric ohlcv_close must not be used as the price.
    ctx = StrategyContext(registry=_WorkingRegistry(), bridge=None, strategy=_NoPositionStrategy())
    snap = {"ohlcv_close": 0.0, "ohlcv_5m_close": _LIVE_CLOSE}
    _feed_snapshot(ctx, snap, 1_710_000_000_000)
    assert ctx.registry.get("ohlcv_close") == _LIVE_CLOSE
