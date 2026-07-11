"""JD-A-R5 FIX L2 — the cache lane must run the same B1 fail-fast exit-
condition-module validation the replay runs at ``on_start``, so an INVALID
strategy (an ``exit_condition`` on a module inactive for this backtest mode)
aborts the cache lane too, instead of silently booking entries that a fresh
replay would refuse from t=0.

Before this fix, ``_build_strategy_context`` never ran
``strategy.on_start()`` (it hand-builds the same sub-components instead —
see its docstring), so ``_validate_exit_condition_modules()`` (the B1
guard, normally called from ``on_start``) never fired in the cache lane.

JD-B-001 FIX (this file, superseding the JD-A-R5/JD-B-R5 depth-skip
follow-up): the earlier follow-up made L2 SKIP ``module: "depth"``
exit_conditions in the cache lane on the theory that
``_raise_if_depth_actors_required`` (which runs BEFORE any cache load)
already handles every depth strategy. That guard only blocks strategies
whose depth indicator maps to a PORTED actor (DepthSnapshotActor/
WallActor/StackingActor/ExhaustionActor — the ``dom_*``/``walls_*``/
``stacking_*``/``sat_*`` family). A strategy referencing an UNPORTED depth
indicator (``pulling_*``/``spoofing_*``/``layering_*``) maps to NO actor,
so ``depth_actor_trust_tiers`` is empty and that guard passes it through.
Such a strategy then reached L2 with depth genuinely inactive in the
cache-lane bridge (it always builds with no depth data) — the SAME
condition a fresh replay's unscoped ``on_start`` check flags as
``BacktestInvalidStrategyError`` at t=0. The depth-skip masked that,
making the cache lane silently diverge from the replay's terminal
classification for unported-depth-exit strategies (JD-B-001). L2 now runs
UNSCOPED again (no depth skip) — depth and non-depth inactive-module exit
conditions are both flagged INVALID here, matching the replay exactly.
Ported-depth strategies still never reach this classification in
production because ``_raise_if_depth_actors_required`` front-runs them.

NOTE: a genuinely-inactive-non-depth-module scenario cannot be reproduced
via a loaded YAML file — ``strategy_loader`` already rejects (at load time,
before L2 ever runs) any exit_condition module name outside
``{'depth', 'general', 'orderflow', 'technical'}``, and of those four,
only ``'depth'`` is ever inactive in the backtest modes this evaluator
uses (precise/fast). So the "non-depth inactive module" branch of L2 is
tested directly against the private method (bypassing the loader), which
is the only way to exercise it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend_nautilus.signals.models import (
    BacktestInvalidStrategyError,
    ExitCondition,
    PositionSizeConfig,
    Strategy,
)

STRATEGY_NAME = "r5_l2_invalid_exit_condition_depth"

_YAML = """
name: "{name}"
version: "1.0"
description: "L2 fixture: exit_condition references an inactive module (depth)."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 600
max_daily_trades: 50

allowed_market_modes:
  - RANGE
  - TRENDING_BULLISH
  - TRENDING_BEARISH
  - TRANSITION

required_conditions:
  - module: "general"
    indicator: "vwap_session_tap"
    operator: "=="
    value: true
    description: "entry condition, irrelevant to this fixture"

optional_conditions:
  min_required: 0
  conditions: []

exit_conditions:
  - module: "depth"
    indicator: "dom_imbalance_pct"
    operator: "<"
    value: 0.0
    description: "exit_condition on 'depth' — must not be false-flagged by L2"

stop_loss:
  type: "fixed_pct"
  value: 0.3

take_profit:
  type: "rr_ratio"
  value: 1.0

position_size:
  sizing_mode: "fixed_usd"
  fixed_usd_amount: 333.33

exit_config:
  trailing:
    enabled: false
  tp1_close_pct: 100
  context_invalidation: false
  max_hold_seconds: 1800
  exit_on_exhaustion: false

tags:
  - test
""".format(name=STRATEGY_NAME)


@pytest.fixture
def strategies_dir(tmp_path):
    d = tmp_path / "strategies"
    d.mkdir()
    (d / f"{STRATEGY_NAME}.yaml").write_text(_YAML, encoding="utf-8")
    return d


def _make_synthetic_day_cache(date: str, n_snaps: int = 5):
    from backend_nautilus.backtest.cache import CacheKey, DayCache, RegistrySnapshot

    key = CacheKey(
        date=date,
        symbol="BTCUSDT",
        code_hash="testhash",
        actor_plan_hash="testhash",
        execution_mode="compat_fixed_slippage",
    )
    base_ts = int(
        datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
    )
    snaps = [
        RegistrySnapshot(
            timestamp_ms=base_ts + i * 300_000,
            values={
                "ohlcv_close": 80000.0 + i * 10,
                "ohlcv_5m_high": 80010.0 + i * 10,
                "ohlcv_5m_low": 79990.0 + i * 10,
            },
            metadata={},
        )
        for i in range(n_snaps)
    ]
    return DayCache(key=key, snapshots=snaps, total_ticks=n_snaps * 100)


class TestBuildStrategyContextClassifiesDepthLikeReplay:
    """JD-B-001 fix: a 'depth' exit_condition IS flagged INVALID by L2 in the
    cache lane, at context-build time — matching exactly what a fresh
    replay's unscoped ``on_start`` check does at t=0. These tests call
    ``_build_strategy_context`` directly (bypassing
    ``_raise_if_depth_actors_required``, the way a real production call
    never can for a PORTED-depth indicator like ``dom_imbalance_pct``) to
    exercise the context-build classification in isolation."""

    def test_depth_exit_condition_is_flagged_invalid(self, strategies_dir):
        from backend_nautilus.backtest.nautilus_cache_evaluator import _build_strategy_context

        ctx = _build_strategy_context(
            STRATEGY_NAME,
            strategies_dir=str(strategies_dir),
            date_from="2026-03-10",
            date_to="2026-03-10",
            initial_capital=500.0,
            leverage=5,
            slippage_pct=0.01,
            taker_fee=0.00055,
            execution_mode="compat_fixed_slippage",
        )
        assert ctx.invalid_strategy is True
        assert ctx.invalid_error is not None
        assert "depth" in ctx.invalid_error

    def test_momentum_long_is_flagged_invalid(self):
        """Real catalog regression check: momentum_long has 'depth'
        exit_conditions (sat_on_bid, dom_imbalance_pct) and, when
        _build_strategy_context is called directly (bypassing the depth
        guard), must be flagged INVALID by L2 — matching the fresh replay's
        on_start classification for this strategy. In production,
        momentum_long never actually reaches this call because
        `_raise_if_depth_actors_required` (dom_imbalance_pct maps to
        DepthSnapshotActor) blocks it first — see
        TestSingleStrategyCacheLaneAbortsLikeReplayOnDepth below."""
        from backend_nautilus.backtest.nautilus_cache_evaluator import _build_strategy_context

        ctx = _build_strategy_context(
            "momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        assert ctx.invalid_strategy is True
        assert ctx.invalid_error is not None


class TestValidateExitConditionModulesCatchesAnyInactiveModule:
    """L2's guard catches ANY inactive module (depth included) — no
    special-casing. Non-depth branch is exercised directly against the
    private method with a stub bridge, since a real loaded YAML can never
    reach it (the loader already rejects unknown module names earlier —
    see module docstring)."""

    def _strategy_with_exit_module(self, module: str) -> Strategy:
        return Strategy(
            name="fixture",
            version="1.0",
            description="fixture",
            direction="LONG",
            exit_conditions=[
                ExitCondition(
                    module=module,
                    indicator="some_indicator",
                    operator="<",
                    value=0.0,
                    description=f"exit_condition on module '{module}'",
                )
            ],
            position_size=PositionSizeConfig(),
        )

    def _make_strategy_obj(self, *, active_modules: set[str], exit_module: str):
        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        obj = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
        obj._trigger_evaluator = SimpleNamespace(
            _backtest_mode=True, _backtest_mode_str="precise"
        )
        obj._bridge = SimpleNamespace(
            get_module=lambda name: object() if name in active_modules else None
        )
        obj._strategies = {"fixture": self._strategy_with_exit_module(exit_module)}
        obj._config = SimpleNamespace(backtest_mode="precise")
        return obj

    def test_inactive_non_depth_module_raises(self):
        obj = self._make_strategy_obj(active_modules={"general"}, exit_module="orderflow")
        with pytest.raises(BacktestInvalidStrategyError, match="orderflow"):
            obj._validate_exit_condition_modules()

    def test_inactive_depth_module_also_raises(self):
        # bridge has "depth" inactive (as in the real cache lane AND the
        # real replay's on_start) — must raise, no skip mechanism exists.
        obj = self._make_strategy_obj(active_modules={"general"}, exit_module="depth")
        with pytest.raises(BacktestInvalidStrategyError, match="depth"):
            obj._validate_exit_condition_modules()


class TestSingleStrategyCacheLaneAbortsLikeReplayOnDepth:
    def test_evaluate_from_nautilus_cache_aborts_via_depth_guard_not_l2(
        self, strategies_dir, monkeypatch
    ):
        """A PORTED-depth exit_condition strategy (dom_imbalance_pct) aborts
        the cache lane via the dedicated depth guard
        (_raise_if_depth_actors_required), which fires BEFORE
        _build_strategy_context/L2 is ever reached — so it never reaches L2's
        classification at all. This documents why ported depth never
        surfaces the JD-B-001 divergence: only UNPORTED depth indicators
        (pulling_*/spoofing_*/layering_*, see
        test_cache_l2_depth_exit_parity.py) reach L2 in production."""
        from backend_nautilus.backtest.cache import CacheStorage
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            NautilusCacheDepthUnsupportedError,
            evaluate_from_nautilus_cache,
        )

        fake_day = _make_synthetic_day_cache("2026-03-10")
        monkeypatch.setattr(
            CacheStorage, "load_range_strict", lambda self, keys: [fake_day]
        )

        # dom_imbalance_pct maps to DepthSnapshotActor (SCREENING-tier), so
        # the dedicated depth guard rejects this strategy — via its own
        # clean NautilusCacheDepthUnsupportedError, BEFORE L2 ever runs.
        with pytest.raises(NautilusCacheDepthUnsupportedError):
            evaluate_from_nautilus_cache(
                strategy_name=STRATEGY_NAME,
                date_from="2026-03-10",
                date_to="2026-03-10",
                initial_capital=500.0,
                leverage=5,
                fees_pct=0.055,
                slippage_pct=0.01,
                strategies_dir=str(strategies_dir),
                cache_dir=Path("unused"),
                verbose=False,
            )
