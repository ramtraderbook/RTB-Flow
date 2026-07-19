"""Tests for `force_layering_actor` on `build_raw_actors_and_strategy` (Phase 6,
raw-L2 depth feed pilot — live rail's additive escape hatch).

The live rail (`scripts/run_live_nautilus.py`) always calls with
`actor_plan=None` (canonical "no dep-plan pruning" invariant — see
`test_engine_runner_depth_wireup.py::test_depth_actor_excluded_when_actor_
plan_is_none`). `force_layering_actor` is the ONLY way live can pull in
`LayeringActor` without providing an `actor_plan` (which would prune every
other actor down to just what that plan needs). These tests prove:
  (a) default (`force_layering_actor=False`) behavior is byte-identical to
      before this flag existed — LayeringActor absent, 27 canonical actors;
  (b) `force_layering_actor=True` adds LayeringActor WITHOUT dropping any
      canonical actor (the "always build all 27" invariant survives);
  (c) `depth_active` on the built strategy config reflects the flag.
"""
from __future__ import annotations

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.depth.layering_actor import LayeringActor


def _backtest_config(**overrides) -> BacktestConfig:
    defaults = dict(
        strategy_file="",
        strategy_name=None,
        execution_mode="nautilus_trade_fill",
    )
    defaults.update(overrides)
    return BacktestConfig(**defaults)


class TestForceLayeringActorDefault:
    def test_default_false_excludes_layering_actor_and_keeps_27_canonical(self, tmp_path):
        instrument = make_instrument()
        strategies_dir = tmp_path / "strategies"
        strategies_dir.mkdir()

        actors, _strategy = build_raw_actors_and_strategy(
            registry=object(),
            data_dir=tmp_path,
            instrument_id=instrument.id,
            replay_start_ms=0,
            strategies_dir=str(strategies_dir),
            backtest_config=_backtest_config(),
            actor_plan=None,
        )

        assert not any(isinstance(a, LayeringActor) for a in actors)
        assert len(actors) == 27


class TestForceLayeringActorTrue:
    def test_true_adds_layering_actor_without_pruning_canonical_actors(self, tmp_path):
        instrument = make_instrument()
        strategies_dir = tmp_path / "strategies"
        strategies_dir.mkdir()

        actors, _strategy = build_raw_actors_and_strategy(
            registry=object(),
            data_dir=tmp_path,
            instrument_id=instrument.id,
            replay_start_ms=0,
            strategies_dir=str(strategies_dir),
            backtest_config=_backtest_config(),
            actor_plan=None,
            force_layering_actor=True,
        )

        layering_instances = [a for a in actors if isinstance(a, LayeringActor)]
        assert len(layering_instances) == 1
        # 27 canonical actors + 1 LayeringActor -- the "always build all
        # canonical actors" invariant survives the additive escape hatch.
        assert len(actors) == 28

    def test_depth_active_true_on_strategy_config_when_forced(self, tmp_path):
        instrument = make_instrument()
        strategies_dir = tmp_path / "strategies"
        strategies_dir.mkdir()

        _actors, strategy = build_raw_actors_and_strategy(
            registry=object(),
            data_dir=tmp_path,
            instrument_id=instrument.id,
            replay_start_ms=0,
            strategies_dir=str(strategies_dir),
            backtest_config=_backtest_config(),
            actor_plan=None,
            force_layering_actor=True,
        )

        assert strategy._config.depth_active is True

    def test_depth_active_false_on_strategy_config_when_not_forced(self, tmp_path):
        instrument = make_instrument()
        strategies_dir = tmp_path / "strategies"
        strategies_dir.mkdir()

        _actors, strategy = build_raw_actors_and_strategy(
            registry=object(),
            data_dir=tmp_path,
            instrument_id=instrument.id,
            replay_start_ms=0,
            strategies_dir=str(strategies_dir),
            backtest_config=_backtest_config(),
            actor_plan=None,
        )

        assert strategy._config.depth_active is False

    def test_backtest_actor_plan_gating_unaffected_by_default_force_flag(self, tmp_path):
        """Regression: an explicit actor_plan WITHOUT LayeringActor must still
        exclude it even though `force_layering_actor` defaults to False (no
        interaction between the two gating mechanisms)."""
        from backend_nautilus.backtest.actor_planner import ActorPlan

        instrument = make_instrument()
        strategies_dir = tmp_path / "strategies"
        strategies_dir.mkdir()

        plan = ActorPlan(actors=["VWAPActor", "OHLCVActor"])
        actors, _strategy = build_raw_actors_and_strategy(
            registry=object(),
            data_dir=tmp_path,
            instrument_id=instrument.id,
            replay_start_ms=0,
            strategies_dir=str(strategies_dir),
            backtest_config=_backtest_config(),
            actor_plan=plan,
        )

        assert not any(isinstance(a, LayeringActor) for a in actors)
