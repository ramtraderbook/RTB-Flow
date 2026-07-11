"""JD-A-R5 FIX L2 — the cache lane must run the same B1 fail-fast exit-
condition-module validation the replay runs at ``on_start``, so an INVALID
strategy (an ``exit_condition`` on a module inactive for this backtest mode)
aborts the cache lane too, instead of silently booking entries that a fresh
replay would refuse from t=0.

Before this fix, ``_build_strategy_context`` never ran
``strategy.on_start()`` (it hand-builds the same sub-components instead —
see its docstring), so ``_validate_exit_condition_modules()`` (the B1
guard, normally called from ``on_start``) never fired in the cache lane.

JD-A-R5/JD-B-R5 FOLLOW-UP FIX (post-L2 regression): the cache lane's
``RegistryBridge`` is ALWAYS built with ``depth_active=False`` (the cache
carries no depth data at all — see ``_raise_if_depth_actors_required``), so
running L2's guard unscoped against ``module: "depth"`` exit_conditions
false-flagged every real depth strategy (momentum_long, absorption_fade_*,
...) as INVALID at context-build time, even though the dedicated depth
guard (``_raise_if_depth_actors_required``, which runs BEFORE any cache
load in both public entry points) already correctly fails closed on those.
L2 now skips ``module: "depth"`` conditions and defers depth entirely to
that guard — L2 only validates genuinely inactive NON-DEPTH modules, which
is its original intent.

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


class TestBuildStrategyContextDoesNotFalseInvalidateDepth:
    """JD-A-R5/JD-B-R5 follow-up fix: a 'depth' exit_condition must NOT be
    flagged INVALID by L2 in the cache lane — the cache-lane bridge is
    always depth_active=False, but depth strategies are already correctly
    fail-closed by the dedicated ``_raise_if_depth_actors_required`` guard
    at a higher level, not by L2."""

    def test_depth_exit_condition_not_false_invalidated(self, strategies_dir):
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
        assert ctx.invalid_strategy is False
        assert ctx.invalid_error is None

    def test_momentum_long_not_false_invalidated(self):
        """Real catalog regression check: momentum_long has 'depth'
        exit_conditions and must build a context without being flagged
        INVALID by L2 (this is the exact scenario the JD-A-001/JD-B-001
        regression reported)."""
        from backend_nautilus.backtest.nautilus_cache_evaluator import _build_strategy_context

        ctx = _build_strategy_context(
            "momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        assert ctx.invalid_strategy is False
        assert ctx.invalid_error is None


class TestValidateExitConditionModulesStillCatchesNonDepth:
    """L2's original intent — a genuinely inactive NON-DEPTH module — must
    still be caught. Exercised directly against the private method with a
    stub bridge, since a real loaded YAML can never reach this branch (the
    loader already rejects unknown module names earlier — see module
    docstring)."""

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

    def test_inactive_non_depth_module_still_raises(self):
        obj = self._make_strategy_obj(active_modules={"general"}, exit_module="orderflow")
        with pytest.raises(BacktestInvalidStrategyError, match="orderflow"):
            obj._validate_exit_condition_modules(skip_modules={"depth"})

    def test_skipped_depth_module_does_not_raise(self):
        # bridge has "depth" inactive (as in the real cache lane), but it's
        # in skip_modules — must not raise.
        obj = self._make_strategy_obj(active_modules={"general"}, exit_module="depth")
        obj._validate_exit_condition_modules(skip_modules={"depth"})  # no raise

    def test_unscoped_call_still_catches_depth(self):
        # No skip_modules → old, unscoped behavior preserved for callers
        # that DO want depth caught (e.g. the real replay's on_start()).
        obj = self._make_strategy_obj(active_modules={"general"}, exit_module="depth")
        with pytest.raises(BacktestInvalidStrategyError, match="depth"):
            obj._validate_exit_condition_modules()


class TestSingleStrategyCacheLaneAbortsLikeReplayOnDepth:
    def test_evaluate_from_nautilus_cache_does_not_raise_for_depth_exit_condition(
        self, strategies_dir, monkeypatch
    ):
        """A depth exit_condition strategy no longer aborts the cache lane
        via L2 — the dedicated depth guard (_raise_if_depth_actors_required)
        is the one responsible for rejecting depth strategies, and it fires
        BEFORE _build_strategy_context/L2 is ever reached."""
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
        # the dedicated depth guard rejects this strategy — but via its own
        # clean NautilusCacheDepthUnsupportedError, NOT via L2's
        # BacktestInvalidStrategyError. This proves L2 is no longer the one
        # aborting depth strategies.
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
