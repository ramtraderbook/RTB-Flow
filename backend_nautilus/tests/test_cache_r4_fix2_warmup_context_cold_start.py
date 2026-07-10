"""JD-R4 FIX 2 — the warmup-matched fresh lane must cold-start
market_mode/context classification at the ``date_from`` boundary, mirroring
the cache-eval lane's construction-time cold seed.

Root cause: ``_reset_strategy_trade_state_at_boundary`` (added for JD-A-003)
reset the strategy's own TRADE bookkeeping at ``date_from`` but explicitly
left ``MarketModeClassifier``/``ContextEvaluator`` state untouched — the
warmup replay carries a WARM ``current_mode``/``mode_since``/
``_cached_state`` past ``date_from``, while the cache-eval lane's
``_build_strategy_context`` always constructs a BRAND NEW classifier/
evaluator pair and cold-seeds it via ``context_evaluator.evaluate(0.0,
0.0)``. In the FIRST 4h window after ``date_from`` the two lanes can
therefore classify a DIFFERENT market_mode — a false divergence in
``compare_entry_times`` that is an artifact of this parity check's own
warmup lane, not an evaluator bug.

This test proves the reset directly at the classifier/evaluator level: seed
a WARM **registry** (as a warmup replay would leave it — real
``bar_stats_4h_history``/``vwap_session`` data that ``classify()`` reads and
would classify as TRENDING_BULLISH), then assert the reset still restores
the exact cold values ``_build_strategy_context`` uses.

IMPORTANT (why this must seed the REGISTRY, not just
``market_mode.current_mode``): a prior version of this test only mutated
``strat._market_mode.current_mode`` directly, with an EMPTY registry behind
it. That masked the real bug entirely — the (then-buggy) reset called
``context_evaluator.evaluate(0.0, 0.0)``, which invokes
``MarketModeClassifier.classify()``; against an EMPTY registry,
``classify()`` takes its early-return branch (``if not bar_history ...:
return self.current_mode``) and trivially returns whatever
``current_mode`` was just reset to (RANGE) — the SAME value the old,
buggy code produced by accident, with the SAME test outcome as the fixed
code. Only a WARM registry (>=6 4h bars) makes ``classify()`` actually run
its trend logic and reveal the divergence.
"""
from __future__ import annotations

from backend_nautilus.backtest.cache_verify import (
    _reset_strategy_trade_state_at_boundary,
)
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_evaluator import ContextEvaluator
from backend_nautilus.signals.market_mode import MarketModeClassifier
from backend_nautilus.signals.models import MarketMode


def _seed_warm_trending_bullish_registry(registry: RegistryAdapter) -> None:
    """Populate the registry with data that ``classify()`` reads as a
    decisive TRENDING_BULLISH verdict — monotonically higher highs/lows over
    the last 3 bars (HH+HL) with closes above vwap_session in >=2 of them."""
    bars = [
        {"high": 100.0 + i, "low": 90.0 + i, "close": 95.0 + i}
        for i in range(6)
    ]
    registry.set("bar_stats_4h_history", bars)
    registry.set("vwap_session", 80.0)
    registry.set("vah_4h", None)
    registry.set("val_4h", None)
    registry.set("ohlcv_4h_close", None)
    registry.set("oi_squeeze_4h", False)
    registry.set("cvd_divergence_4h", None)


class _FakeStrategyWithContext:
    """Minimal stand-in wiring the SAME context objects
    ``_build_strategy_context`` attaches to a real ``YAMLSignalStrategy``."""

    def __init__(self, registry: RegistryAdapter | None = None) -> None:
        registry = registry if registry is not None else RegistryAdapter()
        bridge = RegistryBridge(registry, mode="precise")
        market_mode = MarketModeClassifier(bridge)
        market_mode._backtest_mode = True
        context_evaluator = ContextEvaluator(bridge, market_mode)
        context_evaluator._backtest_mode = True

        self._current_position = None
        self._pending_native_exit = None
        self._pending_native_entry = None
        self._native_open_trade = None
        self._daily_count: dict = {}
        self._last_day: int = -1
        self._last_signal_time: dict = {}
        self._sim = None
        self.registry = registry
        self._market_mode = market_mode
        self._context_evaluator = context_evaluator
        self._context = context_evaluator.evaluate(0.0, 0.0)


class TestWarmupContextColdStartAtBoundary:
    def test_warm_registry_reset_to_cold_range(self):
        registry = RegistryAdapter()
        strat = _FakeStrategyWithContext(registry=registry)

        # Simulate what a warmup replay leaves behind: a REAL warm registry
        # (>=6 4h bars showing higher-highs/higher-lows, closes above VWAP)
        # that classify() would read as TRENDING_BULLISH, plus the
        # classifier state a live warmup replay would carry forward.
        _seed_warm_trending_bullish_registry(registry)
        strat._market_mode.current_mode = MarketMode.TRENDING_BULLISH
        strat._market_mode.mode_since = 1_700_000_000_000.0
        strat._context_evaluator._cached_state = strat._context_evaluator.evaluate(
            1_700_000_000_000.0, 1_700_014_400_000.0
        )
        strat._context_evaluator._cached_4h_boundary_ms = 1_700_000_000_000

        # Sanity: with the warm registry seeded, evaluate() really does
        # classify TRENDING_BULLISH (proves the seeding is effective and the
        # test would actually catch the bug).
        assert strat._context_evaluator._cached_state.market_mode == MarketMode.TRENDING_BULLISH.value

        _reset_strategy_trade_state_at_boundary(strat, date_from="2026-03-10")

        # Same cold values _build_strategy_context seeds a brand-new
        # classifier/evaluator pair with — even though the registry BEHIND
        # this classifier is still fully warm (indicator state stays warm by
        # design; only the classifier's own carried-forward mode resets).
        assert strat._market_mode.current_mode == MarketMode.RANGE
        assert strat._market_mode.mode_since == 0.0
        assert strat._context_evaluator._cached_state is not None
        assert strat._context_evaluator._cached_4h_boundary_ms == 0
        assert strat._context.market_mode == MarketMode.RANGE.value
        # JD-A-R5-003: byte-exact parity with _build_strategy_context's
        # construction-time cold seed, which calls
        # context_evaluator.evaluate(0.0, 0.0) -> valid_until == 0.0 (NOT the
        # next 4h close boundary).
        assert strat._context.valid_until == 0.0

    def test_no_market_mode_attribute_is_a_noop(self):
        """A strategy stand-in without the context attributes wired (e.g. the
        trade-state-only fake in the sibling sim-equity test) must not error."""

        class _BareStrategy:
            def __init__(self) -> None:
                self._current_position = None
                self._pending_native_exit = None
                self._pending_native_entry = None
                self._native_open_trade = None
                self._daily_count: dict = {}
                self._last_day: int = -1
                self._last_signal_time: dict = {}
                self._sim = None

        strat = _BareStrategy()
        _reset_strategy_trade_state_at_boundary(strat, date_from="2026-03-10")
        assert not hasattr(strat, "_market_mode")
