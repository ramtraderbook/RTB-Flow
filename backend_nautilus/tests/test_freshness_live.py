"""Tests for FreshnessTracker live-mode integration.

Verifies that:
1. FreshnessTracker starts stale (no ticks received).
2. After touch("aggTrade"), is_fresh returns True within threshold.
3. After 30s of no touches, has_critical_stale returns True.
4. TriggerEvaluator.evaluate_strategy degrades to HOLD when aggTrade is stale.
5. After ticks resume (touch), evaluate_strategy proceeds normally.

These tests are UNIT-LEVEL — no Nautilus kernel, no actors, no live WS.
"""
from __future__ import annotations

import pytest

from backend_nautilus.signals.freshness import FreshnessTracker, FreshnessConfig


# ── FreshnessTracker unit tests ────────────────────────────────────────────────

class TestFreshnessTracker:
    """Unit tests for the FreshnessTracker itself."""

    def test_starts_stale(self):
        """A freshly created tracker reports aggTrade as stale (never touched)."""
        ft = FreshnessTracker()
        now_ms = 1_000_000_000.0

        assert ft.is_fresh("aggTrade", now_ms) is False

    def test_fresh_after_touch(self):
        """After touch(), aggTrade is fresh."""
        ft = FreshnessTracker()
        now_ms = 1_000_000_000.0

        ft.touch("aggTrade", now_ms)
        assert ft.is_fresh("aggTrade", now_ms) is True

    def test_stale_after_threshold(self):
        """After max_age seconds elapse, aggTrade becomes stale."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        max_age_s = ft.config.max_age["aggTrade"]  # 30s

        ft.touch("aggTrade", t0_ms)
        # Exactly at threshold: still fresh
        assert ft.is_fresh("aggTrade", t0_ms + max_age_s * 1000) is True
        # 1ms over threshold: stale
        assert ft.is_fresh("aggTrade", t0_ms + max_age_s * 1000 + 1) is False

    def test_has_critical_stale_no_touches(self):
        """Without any touches, has_critical_stale returns True for aggTrade."""
        ft = FreshnessTracker()
        now_ms = 1_000_000_000.0

        has_stale, stale_list = ft.has_critical_stale(now_ms)
        assert has_stale is True
        assert "aggTrade" in stale_list

    def test_has_critical_stale_fresh(self):
        """When aggTrade is fresh, has_critical_stale returns False."""
        ft = FreshnessTracker()
        now_ms = 1_000_000_000.0

        ft.touch("aggTrade", now_ms)
        has_stale, stale_list = ft.has_critical_stale(now_ms)
        assert has_stale is False
        assert stale_list == []

    def test_has_critical_stale_expired(self):
        """When aggTrade was touched but expired, has_critical_stale returns True."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        max_age_s = ft.config.max_age["aggTrade"]

        ft.touch("aggTrade", t0_ms)
        # Advance 31s (> 30s threshold)
        now_ms = t0_ms + (max_age_s + 1) * 1000
        has_stale, stale_list = ft.has_critical_stale(now_ms)
        assert has_stale is True
        assert "aggTrade" in stale_list

    def test_reset_clears_state(self):
        """reset() clears all tracked timestamps."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0

        ft.touch("aggTrade", t0_ms)
        assert ft.is_fresh("aggTrade", t0_ms) is True

        ft.reset()
        assert ft.is_fresh("aggTrade", t0_ms) is False

    def test_get_age_seconds_none_if_not_touched(self):
        """get_age_seconds returns None for sources never touched."""
        ft = FreshnessTracker()
        assert ft.get_age_seconds("aggTrade", 1_000_000_000.0) is None

    def test_get_age_seconds_returns_elapsed(self):
        """get_age_seconds returns correct elapsed seconds."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        elapsed_s = 15.0

        ft.touch("aggTrade", t0_ms)
        age = ft.get_age_seconds("aggTrade", t0_ms + elapsed_s * 1000)
        assert age == pytest.approx(elapsed_s, abs=0.001)

    def test_non_critical_source_does_not_affect_critical_stale(self):
        """Stale non-critical sources do not trigger has_critical_stale."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0

        # Touch aggTrade (critical) — keep it fresh
        ft.touch("aggTrade", t0_ms)
        # Do NOT touch "depth" (non-critical)

        has_stale, stale_list = ft.has_critical_stale(t0_ms)
        assert has_stale is False

    def test_health_report(self):
        """get_health_report returns a dict with per-source info."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        ft.touch("aggTrade", t0_ms)

        report = ft.get_health_report(t0_ms)
        assert "aggTrade" in report
        entry = report["aggTrade"]
        assert entry["is_fresh"] is True
        assert entry["is_critical"] is True
        assert entry["age_seconds"] == pytest.approx(0.0, abs=0.01)


# ── TriggerEvaluator integration: stale → HOLD ────────────────────────────────

class TestTriggerEvaluatorFreshness:
    """Integration: TriggerEvaluator degrades to HOLD when aggTrade is stale."""

    def _make_strategy(self):
        """Create a minimal strategy that would normally produce LONG."""
        from backend_nautilus.signals.models import (
            Strategy as SignalStrategy,
            OptionalConditionsConfig,
        )
        return SignalStrategy(
            name="test_stale",
            version="1.0",
            description="Freshness test strategy",
            direction="LONG",
            allowed_market_modes=["TRENDING_BULLISH", "RANGE", "TRANSITION"],
            required_conditions=[],
            optional_conditions=OptionalConditionsConfig(
                min_required=0, conditions=[]
            ),
        )

    def _make_context(self, now_ms: float):
        """Create a valid context that allows LONG."""
        from backend_nautilus.signals.context_state import ContextState
        ctx = ContextState()
        ctx.market_mode = "TRENDING_BULLISH"
        ctx.evaluated_at = now_ms
        ctx.valid_until = now_ms + 14_400_000  # 4h from now
        ctx.direction_allowed = "LONG"
        return ctx

    def _make_registry(self):
        """Create a minimal RegistryBridge with a real RegistryAdapter."""
        from backend_nautilus.registry.adapter import RegistryAdapter
        from backend_nautilus.registry.bridge import RegistryBridge
        adapter = RegistryAdapter()
        bridge = RegistryBridge(adapter, mode="precise")
        return bridge

    def test_stale_aggTrade_yields_hold(self):
        """When FreshnessTracker reports aggTrade stale, evaluate_strategy returns HOLD."""
        from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

        ft = FreshnessTracker()
        registry = self._make_registry()
        evaluator = TriggerEvaluator(registry, freshness_tracker=ft)
        evaluator._backtest_mode = False  # live mode

        strategy = self._make_strategy()
        t0_ms = 1_000_000_000.0
        context = self._make_context(t0_ms)

        # No touch → aggTrade is stale → must be HOLD
        result = evaluator.evaluate_strategy(strategy, context, t0_ms)
        assert result.signal == "HOLD"
        assert "critical_stale" in result.reason

    def test_fresh_aggTrade_proceeds(self):
        """When aggTrade is fresh, evaluate_strategy proceeds normally (not forced HOLD)."""
        from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

        ft = FreshnessTracker()
        registry = self._make_registry()
        evaluator = TriggerEvaluator(registry, freshness_tracker=ft)
        evaluator._backtest_mode = False  # live mode

        strategy = self._make_strategy()
        t0_ms = 1_000_000_000.0
        context = self._make_context(t0_ms)

        # Touch aggTrade → fresh
        ft.touch("aggTrade", t0_ms)

        # Strategy has no required_conditions and min_required=0 → should NOT be HOLD due to freshness.
        # The result may be LONG or HOLD depending on other conditions, but reason must NOT be critical_stale.
        result = evaluator.evaluate_strategy(strategy, context, t0_ms)
        assert result.reason != "critical_stale"

    def test_stale_becomes_fresh_resumes(self):
        """After stale period, touching aggTrade makes evaluation proceed again."""
        from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

        ft = FreshnessTracker()
        registry = self._make_registry()
        evaluator = TriggerEvaluator(registry, freshness_tracker=ft)
        evaluator._backtest_mode = False

        strategy = self._make_strategy()
        t0_ms = 1_000_000_000.0
        max_age_s = ft.config.max_age["aggTrade"]
        stale_ts = t0_ms + (max_age_s + 1) * 1000  # 31s later

        context = self._make_context(stale_ts)
        context.valid_until = stale_ts + 14_400_000

        # Touch at t0, then check at stale_ts (31s later) → stale
        ft.touch("aggTrade", t0_ms)
        result_stale = evaluator.evaluate_strategy(strategy, context, stale_ts)
        assert result_stale.signal == "HOLD"
        assert "critical_stale" in result_stale.reason

        # Touch again at stale_ts → fresh
        ft.touch("aggTrade", stale_ts)
        result_fresh = evaluator.evaluate_strategy(strategy, context, stale_ts)
        assert "critical_stale" not in result_fresh.reason

    def test_backtest_mode_ignores_freshness(self):
        """In backtest mode (freshness_tracker=None), freshness check is skipped entirely."""
        from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

        # No freshness tracker (backtest mode)
        registry = self._make_registry()
        evaluator = TriggerEvaluator(registry, freshness_tracker=None)
        evaluator._backtest_mode = True  # backtest

        strategy = self._make_strategy()
        t0_ms = 1_000_000_000.0
        context = self._make_context(t0_ms)

        # Even with no ticks (aggTrade never touched), must NOT return critical_stale
        result = evaluator.evaluate_strategy(strategy, context, t0_ms)
        assert result.reason != "critical_stale"


# ── B4: post-reconnect warm-up cool-down ───────────────────────────────────────

class TestWarmupCooldown:
    """Unit tests for FreshnessTracker's B4 gap-detection + warm-up cool-down."""

    def test_first_tick_never_arms_cooldown(self):
        """No prior touch to diff against — must not fabricate a gap at boot."""
        ft = FreshnessTracker()
        ft.touch_agg_trade_with_gap_detection(1_000_000_000.0)
        assert ft.is_in_warmup_cooldown(1_000_000_000.0) is False

    def test_small_gap_does_not_arm_cooldown(self):
        """A gap under the threshold (30s default) must not arm the cool-down."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        ft.touch_agg_trade_with_gap_detection(t0_ms)
        # 5s gap — well under 30s threshold
        ft.touch_agg_trade_with_gap_detection(t0_ms + 5_000)
        assert ft.is_in_warmup_cooldown(t0_ms + 5_000) is False

    def test_large_gap_arms_cooldown(self):
        """A gap over the threshold arms the cool-down window."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        ft.touch_agg_trade_with_gap_detection(t0_ms)
        gap_end_ms = t0_ms + 45_000  # 45s gap > 30s threshold
        ft.touch_agg_trade_with_gap_detection(gap_end_ms)

        assert ft.is_in_warmup_cooldown(gap_end_ms) is True

    def test_cooldown_clears_after_warmup_window(self):
        """After warmup_cooldown_s elapses past the gap-ending tick, cool-down clears."""
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        ft.touch_agg_trade_with_gap_detection(t0_ms)
        gap_end_ms = t0_ms + 45_000
        ft.touch_agg_trade_with_gap_detection(gap_end_ms)
        warmup_s = ft.config.warmup_cooldown_s  # 60s default

        # Still inside warmup window
        assert ft.is_in_warmup_cooldown(gap_end_ms + (warmup_s - 1) * 1000) is True
        # Past the warmup window
        assert ft.is_in_warmup_cooldown(gap_end_ms + (warmup_s + 1) * 1000) is False

    def test_trigger_evaluator_blocks_entries_during_cooldown(self):
        """evaluate_strategy degrades to HOLD (warmup_cooldown_after_gap) while
        the B4 cool-down is active, even though aggTrade is otherwise fresh."""
        from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

        ft = FreshnessTracker()
        registry = self._make_registry()
        evaluator = TriggerEvaluator(registry, freshness_tracker=ft)
        evaluator._backtest_mode = False

        strategy = self._make_strategy()
        t0_ms = 1_000_000_000.0
        ft.touch_agg_trade_with_gap_detection(t0_ms)
        gap_end_ms = t0_ms + 45_000
        ft.touch_agg_trade_with_gap_detection(gap_end_ms)  # arms cool-down

        context = self._make_context(gap_end_ms)
        result = evaluator.evaluate_strategy(strategy, context, gap_end_ms)

        assert result.signal == "HOLD"
        assert "warmup_cooldown_after_gap" in result.reason

    def test_trigger_evaluator_resumes_after_cooldown_clears(self):
        """Once the warm-up window has elapsed, evaluate_strategy no longer
        forces HOLD for the warmup reason."""
        from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

        ft = FreshnessTracker()
        registry = self._make_registry()
        evaluator = TriggerEvaluator(registry, freshness_tracker=ft)
        evaluator._backtest_mode = False

        strategy = self._make_strategy()
        t0_ms = 1_000_000_000.0
        ft.touch_agg_trade_with_gap_detection(t0_ms)
        gap_end_ms = t0_ms + 45_000
        ft.touch_agg_trade_with_gap_detection(gap_end_ms)  # arms cool-down

        warmup_s = ft.config.warmup_cooldown_s
        after_ms = gap_end_ms + (warmup_s + 1) * 1000
        ft.touch_agg_trade_with_gap_detection(after_ms)  # keep aggTrade fresh

        context = self._make_context(after_ms)
        result = evaluator.evaluate_strategy(strategy, context, after_ms)

        assert result.reason != "warmup_cooldown_after_gap"

    def test_backtest_mode_never_gates_on_warmup(self):
        """freshness_tracker=None (backtest) never evaluates the B4 gate —
        must not exist / be reachable at all in that path."""
        from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

        registry = self._make_registry()
        evaluator = TriggerEvaluator(registry, freshness_tracker=None)
        evaluator._backtest_mode = True

        strategy = self._make_strategy()
        t0_ms = 1_000_000_000.0
        context = self._make_context(t0_ms)

        result = evaluator.evaluate_strategy(strategy, context, t0_ms)
        assert result.reason != "warmup_cooldown_after_gap"

    def test_reset_clears_warmup_state(self):
        ft = FreshnessTracker()
        t0_ms = 1_000_000_000.0
        ft.touch_agg_trade_with_gap_detection(t0_ms)
        gap_end_ms = t0_ms + 45_000
        ft.touch_agg_trade_with_gap_detection(gap_end_ms)
        assert ft.is_in_warmup_cooldown(gap_end_ms) is True

        ft.reset()
        assert ft.is_in_warmup_cooldown(gap_end_ms) is False

    # Reuse the same strategy/context/registry builders as TestTriggerEvaluatorFreshness.
    _make_strategy = TestTriggerEvaluatorFreshness._make_strategy
    _make_context = TestTriggerEvaluatorFreshness._make_context
    _make_registry = TestTriggerEvaluatorFreshness._make_registry
