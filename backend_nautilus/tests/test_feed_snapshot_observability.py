"""F5 — _feed_snapshot observability: dropped registry.set values and eval
errors are COUNTED (no longer silently swallowed) and surfaced at finalize.

These are fast unit tests driving _feed_snapshot with minimal fakes — no engine,
no replay.
"""
import logging

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    StrategyContext,
    _feed_snapshot,
)


class _RaisingRegistry:
    """registry.set() raises for the fed value keys → exercises dropped_values.

    Only raises for the keys injected via the counted values-loop; other keys
    (e.g. the internal ohlcv_close seeding set, which is intentionally outside
    the counted path) are stored normally so the test isolates the counter.
    """

    _RAISE_KEYS = ("vwap_5m", "delta_5m")

    def __init__(self):
        self._v: dict = {}

    def set(self, key, value):
        if key in self._RAISE_KEYS:
            raise ValueError("boom")
        self._v[key] = value

    def get(self, key):
        return self._v.get(key)


class _WorkingRegistry:
    def __init__(self):
        self._v: dict = {}

    def set(self, key, value):
        self._v[key] = value

    def get(self, key):
        return self._v.get(key)


class _NoopStrategy:
    def __init__(self, evaluate_raises: bool = False):
        self._sim = None
        self._current_position = None
        self._last_eval_ms = 0.0
        self._strategy_name = "test_strat"
        self._evaluate_raises = evaluate_raises
        self.evaluated = 0

    def _maybe_daily_reset(self, ts_ms):
        pass

    def _evaluate(self, ts_ms):
        self.evaluated += 1
        if self._evaluate_raises:
            raise RuntimeError("eval boom")


def test_feed_snapshot_counts_dropped_registry_set():
    ctx = StrategyContext(
        registry=_RaisingRegistry(), bridge=None, strategy=_NoopStrategy()
    )
    _feed_snapshot(ctx, {"vwap_5m": 1.0, "delta_5m": -2.0}, 1_710_000_000_000)
    # Both set() calls raised → both counted, none silently swallowed.
    assert ctx.dropped_values == 2
    assert ctx.eval_errors == 0


def test_feed_snapshot_counts_eval_errors():
    ctx = StrategyContext(
        registry=_WorkingRegistry(),
        bridge=None,
        strategy=_NoopStrategy(evaluate_raises=True),
    )
    # ohlcv_close present + valid so _feed_snapshot reaches _evaluate, which raises.
    _feed_snapshot(ctx, {"ohlcv_close": 95_000.0}, 1_710_000_000_000)
    assert ctx.eval_errors == 1
    assert ctx.dropped_values == 0


def test_strategy_context_counters_default_zero():
    ctx = StrategyContext(registry=_WorkingRegistry(), bridge=None, strategy=_NoopStrategy())
    assert ctx.dropped_values == 0
    assert ctx.eval_errors == 0
