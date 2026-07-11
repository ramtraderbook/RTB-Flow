"""JD-A-R5 FIX L2 — the cache lane must run the same B1 fail-fast exit-
condition-module validation the replay runs at ``on_start``, so an INVALID
strategy (an ``exit_condition`` on a module inactive for this backtest mode,
e.g. ``depth`` in ``compat_fixed_slippage``/``precise``) aborts the cache lane
too, instead of silently booking entries that a fresh replay would refuse
from t=0.

Before this fix, ``_build_strategy_context`` never ran
``strategy.on_start()`` (it hand-builds the same sub-components instead —
see its docstring), so ``_validate_exit_condition_modules()`` (the B1
guard, normally called from ``on_start``) never fired in the cache lane.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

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
    indicator: "dom_imbalance"
    operator: "<"
    value: 0.0
    description: "exit_condition on an INACTIVE module (depth) in precise mode"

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


class TestBuildStrategyContextValidatesExitConditions:
    def test_invalid_exit_condition_module_marks_context_invalid(self, strategies_dir):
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


class TestSingleStrategyCacheLaneAbortsLikeReplay:
    def test_evaluate_from_nautilus_cache_raises_on_invalid_exit_condition(
        self, strategies_dir, monkeypatch
    ):
        from backend_nautilus.backtest.cache import CacheStorage
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            evaluate_from_nautilus_cache,
        )
        from backend_nautilus.signals.models import BacktestInvalidStrategyError

        fake_day = _make_synthetic_day_cache("2026-03-10")
        monkeypatch.setattr(
            CacheStorage, "load_range_strict", lambda self, keys: [fake_day]
        )

        with pytest.raises(BacktestInvalidStrategyError):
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


class TestBatchCacheLaneIsolatesInvalidExitConditionStrategy:
    def test_batch_marks_invalid_without_aborting_other_strategies(
        self, strategies_dir, monkeypatch
    ):
        """The batch lane must NOT abort the whole run just because ONE
        strategy fails B1 validation at context-build time (JD-A-002
        isolation contract, now also covering L2's validation call)."""
        import shutil

        from backend_nautilus.backtest.cache import CacheStorage
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            batch_evaluate_from_nautilus_cache,
        )

        # A second, VALID strategy sharing the same tmp strategies_dir.
        project_root = Path(__file__).resolve().parents[2]
        valid_name = "05152026_diagnostic_vwap_tap_fidelity"
        shutil.copy(
            project_root / "backend" / "signals" / "strategies" / f"{valid_name}.yaml",
            strategies_dir / f"{valid_name}.yaml",
        )

        fake_day = _make_synthetic_day_cache("2026-03-10")
        monkeypatch.setattr(
            CacheStorage, "load_range_strict", lambda self, keys: [fake_day]
        )

        result = batch_evaluate_from_nautilus_cache(
            strategy_names=[STRATEGY_NAME, valid_name],
            date_from="2026-03-10",
            date_to="2026-03-10",
            strategies_dir=str(strategies_dir),
            cache_dir=Path("unused"),
        )

        assert set(result.keys()) == {STRATEGY_NAME, valid_name}
        _, metrics_invalid, _ = result[STRATEGY_NAME]
        _, metrics_valid, _ = result[valid_name]
        assert metrics_invalid["result_class"] == "INVALID"
        assert metrics_valid["result_class"] in ("SCREENING", "UNRELIABLE")
