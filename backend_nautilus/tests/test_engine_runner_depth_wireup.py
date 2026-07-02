"""Tests for DepthSnapshotActor wireup in engine_runner.py (PR2, Task 5.1).

Covers: (a) `build_raw_actors_and_strategy` constructs `DepthSnapshotActor`
ONLY when explicitly present in `actor_plan.actors` (never via the
`actor_plan=None` "use all actors" fallback — canonical 22-actor plan stays
intact for non-depth builds); (b) `add_depth_data_to_engine` feeds
`BucketedDepthSnapshot` into a native engine via `engine.add_data(...)` and
is a no-op (returns 0, never raises) when no depth_snapshots parquet exists
for the range.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pandas as pd
import pytest

from backend_nautilus.backtest.actor_planner import ActorPlan
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import (
    add_depth_data_to_engine,
    build_raw_actors_and_strategy,
)
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.depth.depth_actor import DepthSnapshotActor


def _backtest_config(**overrides) -> BacktestConfig:
    defaults = dict(
        strategy_file="",
        strategy_name=None,
        execution_mode="nautilus_trade_fill",
    )
    defaults.update(overrides)
    return BacktestConfig(**defaults)


class TestDepthActorGatedInclusion:
    def test_depth_actor_included_when_actor_plan_lists_it(self, tmp_path):
        instrument = make_instrument()
        strategies_dir = tmp_path / "strategies"
        strategies_dir.mkdir()

        plan = ActorPlan(actors=["VWAPActor", "OHLCVActor", "DepthSnapshotActor"])

        actors, _strategy = build_raw_actors_and_strategy(
            registry=object(),
            data_dir=tmp_path,
            instrument_id=instrument.id,
            replay_start_ms=0,
            strategies_dir=str(strategies_dir),
            backtest_config=_backtest_config(),
            actor_plan=plan,
        )

        assert any(isinstance(a, DepthSnapshotActor) for a in actors), (
            "DepthSnapshotActor must be constructed when actor_plan.actors lists it"
        )

    def test_depth_actor_excluded_when_actor_plan_omits_it(self, tmp_path):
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

        assert not any(isinstance(a, DepthSnapshotActor) for a in actors)

    def test_depth_actor_excluded_when_actor_plan_is_none(self, tmp_path):
        """The 'use all actors' fallback (actor_plan=None) must NEVER pull in
        DepthSnapshotActor — canonical 22-actor plan stays intact for every
        non-depth build, including callers that pass actor_plan=None."""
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

        assert not any(isinstance(a, DepthSnapshotActor) for a in actors)
        # 23 canonical actors (FULL_ACTOR_ORDER) — stale "22" predates the
        # LiquidationActor port (canonical-orderflow-coverage); unrelated to
        # this slice's WallActor wiring, corrected here since it blocks the
        # depth-actor-wireup regression suite.
        assert len(actors) == 23, f"Expected 23 canonical actors, got {len(actors)}"


class TestAddDepthDataToEngine:
    def _write_depth_snapshot(self, path, n_rows: int = 3, start_ts_ms: int = 1_768_000_000_000):
        rows = []
        for r in range(n_rows):
            ts_ms = start_ts_ms + r * 1000
            row = {"timestamp": ts_ms, "mark_price": 70200.5}
            for i in range(20):
                row[f"bid_price_{i}"] = 70200.0 - i * 100.0
                row[f"bid_qty_{i}"] = round(1.0 + i * 0.01, 3)
                row[f"ask_price_{i}"] = 70300.0 + i * 100.0
                row[f"ask_qty_{i}"] = round(2.0 + i * 0.01, 3)
            rows.append(row)
        pd.DataFrame(rows).to_parquet(path, index=False)

    def test_adds_depth_data_via_engine_add_data(self, tmp_path):
        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)
        self._write_depth_snapshot(depth_dir / "2026-06-27.parquet", n_rows=5)

        engine = MagicMock()
        count = add_depth_data_to_engine(
            engine=engine,
            data_dir=str(tmp_path),
            symbol="btcusdt",
            date_from="2026-06-27",
            date_to="2026-06-27",
        )

        assert count == 5
        engine.add_data.assert_called_once()
        (added_data,), kwargs = engine.add_data.call_args
        assert len(added_data) == 5
        assert kwargs.get("sort") is False

    def test_missing_depth_parquet_is_a_noop_never_raises(self, tmp_path):
        engine = MagicMock()

        count = add_depth_data_to_engine(
            engine=engine,
            data_dir=str(tmp_path),
            symbol="btcusdt",
            date_from="2026-06-27",
            date_to="2026-06-27",
        )

        assert count == 0
        engine.add_data.assert_not_called()
