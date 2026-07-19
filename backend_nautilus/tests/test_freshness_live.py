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

    def test_last_touch_ms_exposes_exchange_ts_and_reset_clears_it(self):
        """JD R2 (F-A4): the live stale-position watchdog derives its
        clock-skew-immune age in its OWN wall-clock domain, but depends on
        `last_touch_ms('aggTrade')` to detect when the feed last ADVANCED. It is
        wall-clock-free (a pure read of the recorded exchange ts) so freshness.py
        stays fidelity-clean. Lock: it returns None before any touch, the exact
        exchange ts after a touch, advances with a newer touch, and reset()
        clears it. If this getter regressed to None the watchdog would go
        permanently inert (no-op on None) with no other test failing."""
        ft = FreshnessTracker()
        assert ft.last_touch_ms("aggTrade") is None

        ft.touch_agg_trade_with_gap_detection(1_000_000_000.0)
        assert ft.last_touch_ms("aggTrade") == 1_000_000_000.0

        # A newer tick advances the reported exchange ts.
        ft.touch_agg_trade_with_gap_detection(1_000_005_000.0)
        assert ft.last_touch_ms("aggTrade") == 1_000_005_000.0

        # Plain touch() also updates it; an unfed source stays None.
        assert ft.last_touch_ms("open_interest") is None

        ft.reset()
        assert ft.last_touch_ms("aggTrade") is None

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


# ── G11 (fix/live-order-lifecycle-r1) — live-feed-coverage cross-check ─────
#
# LIVE_FED_SOURCES is the single source of truth for "which source groups
# have a real live producer today", derived from the actual touch() call
# sites. find_unfed_condition_sources() is the resolver
# scripts/run_live_nautilus.py's startup gate uses to decide whether a
# strategy is dead-on-arrival (required) or merely degraded (optional).


class TestLiveFedSources:
    """LIVE_FED_SOURCES constant sanity checks."""

    def test_aggtrade_and_open_interest_are_fed(self):
        from backend_nautilus.signals.freshness import LIVE_FED_SOURCES

        assert "aggTrade" in LIVE_FED_SOURCES
        assert "open_interest" in LIVE_FED_SOURCES

    def test_bar_close_groups_are_fed(self):
        """bar_close_* indicators DO receive real live values (Nautilus's own
        bar aggregator from the same tick feed as aggTrade), even though no
        touch("bar_close_*") call site exists — must not false-positive."""
        from backend_nautilus.signals.freshness import LIVE_FED_SOURCES

        for tf in ("5m", "15m", "1h", "4h"):
            assert f"bar_close_{tf}" in LIVE_FED_SOURCES

    def test_default_is_treated_as_fed(self):
        """An indicator with no known prefix mapping resolves to 'default' —
        must NOT be flagged as a known-unfed source (avoid false positives
        on unmapped/future indicators)."""
        from backend_nautilus.signals.freshness import LIVE_FED_SOURCES

        assert "default" in LIVE_FED_SOURCES

    def test_known_inert_sources_are_not_fed(self):
        """The 4 documented INERT sources must stay OUT of LIVE_FED_SOURCES —
        this is the whole point of the G11 gate."""
        from backend_nautilus.signals.freshness import LIVE_FED_SOURCES

        for source in ("top_traders", "ob_depth", "depth", "markPrice"):
            assert source not in LIVE_FED_SOURCES


class TestFindUnfedConditionSources:
    """find_unfed_condition_sources() resolution + filtering."""

    def test_empty_input_returns_empty(self):
        from backend_nautilus.signals.freshness import find_unfed_condition_sources

        assert find_unfed_condition_sources([]) == []

    def test_fed_indicators_produce_no_unfed_entries(self):
        from backend_nautilus.signals.freshness import find_unfed_condition_sources

        fed_indicators = [
            "vwap_session", "delta_net_5m", "cvd_5m", "oi_current",
            "trapped_longs_active_4h", "price_above_vwap",
            "bar_stats_5m_range", "volume_15m_percentile",
        ]
        assert find_unfed_condition_sources(fed_indicators) == []

    def test_unfed_indicators_are_flagged_with_their_source(self):
        from backend_nautilus.signals.freshness import find_unfed_condition_sources

        unfed = find_unfed_condition_sources(
            ["dom_imbalance_pct", "net_long_short_ratio", "ob_depth_bid_5pct", "funding_rate"]
        )
        resolved = dict(unfed)
        assert resolved["dom_imbalance_pct"] == "depth"
        assert resolved["net_long_short_ratio"] == "top_traders"
        assert resolved["ob_depth_bid_5pct"] == "ob_depth"
        assert resolved["funding_rate"] == "markPrice"

    def test_mixed_input_preserves_order_and_only_flags_unfed(self):
        from backend_nautilus.signals.freshness import find_unfed_condition_sources

        indicators = ["vwap_session", "wall_bid_strength", "cvd_5m"]
        unfed = find_unfed_condition_sources(indicators)
        assert unfed == [("wall_bid_strength", "depth")]


class TestLiveFeedCoverageGate:
    """End-to-end: run_live_nautilus._check_live_feed_coverage() against real
    Strategy objects built via load_strategies (no YAML fixtures needed —
    constructs Strategy/SignalCondition objects directly)."""

    def _load_gate(self):
        """Import scripts/run_live_nautilus.py's _check_live_feed_coverage
        the same way test_live_shutdown_persistence.py does."""
        import importlib
        import sys as _sys
        from pathlib import Path as _Path

        repo_root = _Path(__file__).resolve().parents[2]
        scripts_dir = repo_root / "scripts"
        added = []
        for p in (str(repo_root), str(scripts_dir)):
            if p not in _sys.path:
                _sys.path.insert(0, p)
                added.append(p)
        try:
            mod = importlib.import_module("run_live_nautilus")
        finally:
            for p in added:
                _sys.path.remove(p)
        return mod._check_live_feed_coverage

    def _write_strategy_yaml(self, tmp_path, filename: str, body: str):
        (tmp_path / filename).write_text(body, encoding="utf-8")

    def test_normal_aggtrade_oi_strategy_passes_clean(self, tmp_path, caplog):
        """A strategy whose conditions all resolve to fed sources must pass
        with no exit and no warning."""
        check = self._load_gate()
        self._write_strategy_yaml(
            tmp_path,
            "clean_strategy.yaml",
            """
name: clean_strategy
required_conditions:
  - module: general
    indicator: price_above_vwap
    operator: "=="
    value: true
    description: "price above vwap"
  - module: general
    indicator: oi_current
    operator: ">"
    value: 0
    description: "oi positive"
optional_conditions:
  min_required: 1
  conditions:
    - module: orderflow
      indicator: cvd_5m
      operator: ">"
      value: 0
      description: "cvd positive"
exit_conditions:
  - module: general
    indicator: ohlcv_close
    operator: "<"
    value: 0
    description: "never"
direction: "LONG"
stop_loss:
  type: "fixed_pct"
  value: 0.5
""",
        )
        # Must not raise SystemExit.
        check("clean_strategy", str(tmp_path))

    _DEAD_STRATEGY_YAML = """
name: dead_strategy
required_conditions:
  - module: general
    indicator: price_above_vwap
    operator: "=="
    value: true
    description: "price above vwap"
  - module: depth
    indicator: dom_imbalance_pct
    operator: ">"
    value: 0.5
    description: "dom imbalance (depth — no live producer)"
exit_conditions:
  - module: general
    indicator: ohlcv_close
    operator: "<"
    value: 0
    description: "never"
direction: "LONG"
stop_loss:
  type: "fixed_pct"
  value: 0.5
"""

    def test_required_condition_on_unfed_source_errors_but_proceeds_by_default(
        self, tmp_path, caplog, monkeypatch
    ):
        """A REQUIRED condition on a depth-only indicator (no live producer) is
        dead-on-arrival, but by DEFAULT the gate logs a loud ERROR and PROCEEDS
        (does not block launch — several shipped strategies legitimately carry a
        required depth condition, and blocking the flagship on a MEDIUM
        diagnostic would be a disproportionate surprise)."""
        import logging as _logging

        monkeypatch.delenv("RTB_STRICT_LIVE_FEED_COVERAGE", raising=False)
        check = self._load_gate()
        self._write_strategy_yaml(tmp_path, "dead_strategy.yaml", self._DEAD_STRATEGY_YAML)
        with caplog.at_level(_logging.ERROR, logger="live.feed_coverage"):
            # Must NOT raise — default proceeds with a loud error.
            check("dead_strategy", str(tmp_path))
        assert any(
            "dom_imbalance_pct" in r.getMessage() and "NEVER generate" in r.getMessage()
            for r in caplog.records
        ), "required-unfed must emit a loud ERROR naming the offending indicator"

    def test_required_condition_on_unfed_source_exits_in_strict_mode(
        self, tmp_path, monkeypatch
    ):
        """With RTB_STRICT_LIVE_FEED_COVERAGE=1 the gate hard-fails (exit 2) on a
        dead-on-arrival strategy — the opt-in fail-closed posture."""
        monkeypatch.setenv("RTB_STRICT_LIVE_FEED_COVERAGE", "1")
        check = self._load_gate()
        self._write_strategy_yaml(tmp_path, "dead_strategy.yaml", self._DEAD_STRATEGY_YAML)
        with pytest.raises(SystemExit) as exc_info:
            check("dead_strategy", str(tmp_path))
        assert exc_info.value.code == 2

    def test_name_filename_mismatch_still_fires_required_unfed_check(
        self, tmp_path, caplog, monkeypatch
    ):
        """Deferred-safe fix #2 (dict-key bug regression): `load_strategies(...,
        strategy_name=X)` keys its returned dict by the LOADED `Strategy.name`
        field (declared inside the YAML), NOT by the filename `X` passed in —
        and those two routinely differ for real strategies (e.g.
        `momentum_long.yaml` declares `name: "Momentum_OrderFlow_Long"`). A
        `strategies.get(strategy_name)` lookup therefore silently misses for
        essentially every real strategy, turning the dead-on-arrival check
        into a no-op. This must still fire the loud ERROR even when the
        declared `name:` differs from the filename."""
        import logging as _logging

        monkeypatch.delenv("RTB_STRICT_LIVE_FEED_COVERAGE", raising=False)
        check = self._load_gate()
        mismatched_yaml = self._DEAD_STRATEGY_YAML.replace(
            "name: dead_strategy", 'name: "Totally_Different_Declared_Name"'
        )
        self._write_strategy_yaml(tmp_path, "dead_strategy_mismatched.yaml", mismatched_yaml)
        with caplog.at_level(_logging.ERROR, logger="live.feed_coverage"):
            # Must NOT raise — default proceeds with a loud error.
            check("dead_strategy_mismatched", str(tmp_path))
        assert any(
            "dom_imbalance_pct" in r.getMessage() and "NEVER generate" in r.getMessage()
            for r in caplog.records
        ), (
            "required-unfed must still fire even when the declared Strategy.name "
            "differs from the filename passed as strategy_name"
        )

    def test_optional_condition_on_unfed_source_warns_but_proceeds(self, tmp_path, caplog):
        """A strategy whose optional block is STILL SATISFIABLE (enough OTHER
        optional conditions are fed to reach min_required) but has an unfed
        optional must NOT exit — it warns and proceeds. Here min_required=1 with
        one FED optional (delta_positive → aggTrade) + one UNFED optional
        (wall_bid_strength → depth): the gate can still reach 1 via the fed one."""
        import logging as _logging

        check = self._load_gate()
        self._write_strategy_yaml(
            tmp_path,
            "degraded_strategy.yaml",
            """
name: degraded_strategy
required_conditions:
  - module: general
    indicator: price_above_vwap
    operator: "=="
    value: true
    description: "price above vwap"
optional_conditions:
  min_required: 1
  conditions:
    - module: orderflow
      indicator: delta_positive
      operator: "=="
      value: true
      description: "delta positive (aggTrade — fed)"
    - module: depth
      indicator: wall_bid_strength
      operator: ">"
      value: 0.5
      description: "wall strength (depth — no live producer)"
exit_conditions:
  - module: general
    indicator: ohlcv_close
    operator: "<"
    value: 0
    description: "never"
direction: "LONG"
stop_loss:
  type: "fixed_pct"
  value: 0.5
""",
        )
        with caplog.at_level(_logging.WARNING, logger="live.feed_coverage"):
            # Must NOT raise SystemExit — only warns (still satisfiable).
            check("degraded_strategy", str(tmp_path))
        assert any(
            "wall_bid_strength" in rec.message and "degraded_strategy" in rec.message
            and rec.levelname == "WARNING"
            for rec in caplog.records
        )

    def test_unsatisfiable_optional_block_errors_but_proceeds_by_default(
        self, tmp_path, caplog, monkeypatch
    ):
        """JD R2 (F-A5): when min_required exceeds the number of LIVE-FED optional
        conditions, the N-of-M gate can NEVER be met → the strategy is
        dead-on-arrival, exactly like a required-unfed condition. It must emit a
        loud ERROR (not the softer 'degraded' WARNING) and, by default, PROCEED;
        strict mode exits(2)."""
        import logging as _logging

        monkeypatch.delenv("RTB_STRICT_LIVE_FEED_COVERAGE", raising=False)
        check = self._load_gate()
        self._write_strategy_yaml(
            tmp_path,
            "dead_optional_strategy.yaml",
            """
name: dead_optional_strategy
required_conditions:
  - module: general
    indicator: price_above_vwap
    operator: "=="
    value: true
    description: "price above vwap"
optional_conditions:
  min_required: 2
  conditions:
    - module: orderflow
      indicator: delta_positive
      operator: "=="
      value: true
      description: "delta positive (aggTrade — fed)"
    - module: depth
      indicator: wall_bid_strength
      operator: ">"
      value: 0.5
      description: "wall strength (depth — unfed)"
exit_conditions:
  - module: general
    indicator: ohlcv_close
    operator: "<"
    value: 0
    description: "never"
direction: "LONG"
stop_loss:
  type: "fixed_pct"
  value: 0.5
""",
        )
        with caplog.at_level(_logging.ERROR, logger="live.feed_coverage"):
            check("dead_optional_strategy", str(tmp_path))  # must NOT raise by default
        assert any(
            "can NEVER reach" in rec.getMessage() and rec.levelname == "ERROR"
            for rec in caplog.records
        ), "an unsatisfiable optional block must emit a loud ERROR"

    def test_unsatisfiable_optional_block_exits_in_strict_mode(self, tmp_path, monkeypatch):
        """Strict mode hard-fails (exit 2) on an unsatisfiable optional block."""
        monkeypatch.setenv("RTB_STRICT_LIVE_FEED_COVERAGE", "1")
        check = self._load_gate()
        self._write_strategy_yaml(
            tmp_path,
            "dead_optional_strategy2.yaml",
            """
name: dead_optional_strategy2
required_conditions:
  - module: general
    indicator: price_above_vwap
    operator: "=="
    value: true
    description: "price above vwap"
optional_conditions:
  min_required: 2
  conditions:
    - module: orderflow
      indicator: delta_positive
      operator: "=="
      value: true
      description: "delta positive (aggTrade — fed)"
    - module: depth
      indicator: wall_bid_strength
      operator: ">"
      value: 0.5
      description: "wall strength (depth — unfed)"
exit_conditions:
  - module: general
    indicator: ohlcv_close
    operator: "<"
    value: 0
    description: "never"
direction: "LONG"
stop_loss:
  type: "fixed_pct"
  value: 0.5
""",
        )
        with pytest.raises(SystemExit) as exc_info:
            check("dead_optional_strategy2", str(tmp_path))
        assert exc_info.value.code == 2

    def test_timeframe_suffix_resolution_matches_trigger_evaluator(self, tmp_path):
        """A condition with a timeframe field must resolve
        '{indicator}_{timeframe}' exactly like TriggerEvaluator does — proven
        via naked_vpoc (bare -> aggTrade) vs naked_vpoc + timeframe='5m'
        (-> bar_close_5m, still fed, must NOT exit)."""
        check = self._load_gate()
        self._write_strategy_yaml(
            tmp_path,
            "tf_strategy.yaml",
            """
name: tf_strategy
required_conditions:
  - module: general
    indicator: naked_vpoc
    timeframe: "5m"
    operator: ">"
    value: 0
    description: "naked vpoc bar-close variant"
exit_conditions:
  - module: general
    indicator: ohlcv_close
    operator: "<"
    value: 0
    description: "never"
direction: "LONG"
stop_loss:
  type: "fixed_pct"
  value: 0.5
""",
        )
        # Must not raise — bar_close_5m is in LIVE_FED_SOURCES.
        check("tf_strategy", str(tmp_path))
