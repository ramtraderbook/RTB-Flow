"""Phase 3 — RawL2Snapshot replay feed wiring + per-day gating + routing split.

Mirrors `test_backtest_depth_feed_e2e.py`'s `add_depth_data_to_engine` /
`feed_depth_for_day_if_active` pattern (design §7, mold engine_runner.py
:1625-1710), but for the new raw-L2 feed. `DataLoader.iter_raw_l2` is
monkeypatched to a small canned generator — this test's job is FEED WIRING/
ROUTING specifically (does the right CustomData reach `engine.add_data`,
gated on the right predicate), not the loader's own translation fidelity
(covered by `test_raw_l2_translation.py`, WU1) or a real Nautilus engine
integration (that end-to-end path is proven by
`test_backtest_depth_feed_e2e.py` for the bucketed sibling and is out of
scope for this WU per HARD INVARIANT scope — LayeringActor itself, Phase 5,
is not authored yet).

NOTE (JD round1 fix, CRITICAL 2): `add_raw_l2_data_to_engine` now streams
from `DataLoader.iter_raw_l2()` (bounded generator) in
`_RAW_L2_ENGINE_BATCH_MS`-sized batches instead of `DataLoader.load_raw_l2()`
(full-range `list()` materialization) — see engine_runner.py's
`_RAW_L2_ENGINE_BATCH_MS` docstring. The canned counts below (2-3 snapshots)
stay far under one batch (`_RAW_L2_ENGINE_BATCH_MS // sample_interval_ms` =
12,000 at defaults), so `engine.add_data` is still called exactly once per
scenario — the wiring assertions are unchanged.

Also proves the caller-side routing split: a layering-only plan must feed
RawL2Snapshot and NOT the bucketed BucketedDepthSnapshot; a dom-only plan
must feed the bucketed snapshot and NOT RawL2Snapshot; a non-depth plan must
invoke neither loader at all.

Run via .venv-nautilus ONLY:
    C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_raw_l2_feed_wiring.py -v
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend_nautilus.backtest.actor_planner import (
    PlannerMode,
    RAW_L2_ACTORS,
    _BUCKETED_DEPTH_ACTORS,
    plan_for_strategies,
)
from backend_nautilus.signals.models import SignalCondition, Strategy


def _strategy(*conditions: SignalCondition) -> Strategy:
    return Strategy(
        name="test", version="1.0", description="", direction="LONG",
        required_conditions=list(conditions),
    )


def _cond(module: str, indicator: str) -> SignalCondition:
    return SignalCondition(
        module=module, indicator=indicator, timeframe=None,
        operator=">", value=0, description="test",
    )


def _canned_raw_l2_snapshots(n: int = 3):
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.data.depth_data import RawL2Snapshot

    instrument = make_instrument()
    snapshots = []
    for i in range(n):
        ts_ns = i * 100_000_000
        snapshots.append(
            RawL2Snapshot(
                instrument_id=instrument.id,
                bid_prices=[70_000.0 - i],
                bid_qtys=[1.0],
                ask_prices=[70_100.0 + i],
                ask_qtys=[1.0],
                gap=False,
                no_data=False,
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
        )
    return snapshots


class TestAddRawL2DataToEngine:
    """Task 3.1 — mirrors `add_depth_data_to_engine`'s CustomData wrap +
    client_id=ClientId("BINANCE") contract exactly."""

    def test_wraps_snapshots_in_customdata_and_feeds_engine(self, tmp_path, monkeypatch):
        from backend_nautilus.backtest.engine_runner import add_raw_l2_data_to_engine
        from backend_nautilus.backtest.data_loader import DataLoader

        canned = _canned_raw_l2_snapshots(3)
        monkeypatch.setattr(DataLoader, "iter_raw_l2", lambda self, *a, **k: iter(canned))

        mock_engine = MagicMock()
        fed_count = add_raw_l2_data_to_engine(
            mock_engine, str(tmp_path), "btcusdt", "2026-07-09", "2026-07-09"
        )

        assert fed_count == 3
        mock_engine.add_data.assert_called_once()
        _args, kwargs = mock_engine.add_data.call_args
        wrapped = _args[0]
        assert len(wrapped) == 3
        assert kwargs.get("client_id") is not None
        assert str(kwargs["client_id"]) == "BINANCE"
        assert kwargs.get("sort") is False

    def test_no_op_when_loader_returns_empty(self, tmp_path, monkeypatch):
        from backend_nautilus.backtest.engine_runner import add_raw_l2_data_to_engine
        from backend_nautilus.backtest.data_loader import DataLoader

        monkeypatch.setattr(DataLoader, "iter_raw_l2", lambda self, *a, **k: iter(()))

        mock_engine = MagicMock()
        fed_count = add_raw_l2_data_to_engine(
            mock_engine, str(tmp_path), "btcusdt", "2026-07-09", "2026-07-09"
        )

        assert fed_count == 0
        mock_engine.add_data.assert_not_called()


class TestFeedRawL2ForDayIfActive:
    """Task 3.1 — per-day gated feed, mirrors `feed_depth_for_day_if_active`."""

    def test_no_op_when_raw_l2_inactive(self, tmp_path, monkeypatch):
        from backend_nautilus.backtest.engine_runner import feed_raw_l2_for_day_if_active
        from backend_nautilus.backtest.data_loader import DataLoader

        monkeypatch.setattr(
            DataLoader, "iter_raw_l2", lambda self, *a, **k: iter(_canned_raw_l2_snapshots(3))
        )

        mock_engine = MagicMock()
        fed_count = feed_raw_l2_for_day_if_active(
            engine=mock_engine, raw_l2_active=False,
            data_dir=str(tmp_path), symbol="btcusdt", day_str="2026-07-09",
        )

        assert fed_count == 0
        mock_engine.add_data.assert_not_called()

    def test_feeds_when_raw_l2_active(self, tmp_path, monkeypatch):
        from backend_nautilus.backtest.engine_runner import feed_raw_l2_for_day_if_active
        from backend_nautilus.backtest.data_loader import DataLoader

        monkeypatch.setattr(
            DataLoader, "iter_raw_l2", lambda self, *a, **k: iter(_canned_raw_l2_snapshots(2))
        )

        mock_engine = MagicMock()
        fed_count = feed_raw_l2_for_day_if_active(
            engine=mock_engine, raw_l2_active=True,
            data_dir=str(tmp_path), symbol="btcusdt", day_str="2026-07-09",
        )

        assert fed_count == 2
        mock_engine.add_data.assert_called_once()


# ══════════════════════════════════════════════════════════════════════════════
# Caller-side routing predicate (run_backtest_nautilus.py) — HARD INVARIANT
# scenario (b): "the bucketed depth feed does NOT fire for a layering-only
# plan (feed routing correct)".
# ══════════════════════════════════════════════════════════════════════════════

class TestCallerSideRoutingPredicate:
    """Reproduces the exact predicate `run_backtest_nautilus.py` derives from
    the actor plan — `_depth_actor_active` on `_BUCKETED_DEPTH_ACTORS`,
    `_raw_l2_actor_active` on `RAW_L2_ACTORS` — and proves a layering-only
    plan drives ONLY the raw-L2 feed, never the bucketed one, and vice versa
    for a dom-only plan. A non-depth plan drives neither, so neither loader
    is ever invoked."""

    @staticmethod
    def _predicates(plan, dependency_plan_active: bool = True):
        actor_set = set(plan.actors)
        depth_active = dependency_plan_active and bool(actor_set & _BUCKETED_DEPTH_ACTORS)
        raw_l2_active = dependency_plan_active and bool(actor_set & RAW_L2_ACTORS)
        return depth_active, raw_l2_active

    def test_layering_only_plan_drives_raw_l2_not_bucketed(self):
        plan = plan_for_strategies(
            [_strategy(_cond("depth", "layering_signal"))], mode="precise"
        )
        depth_active, raw_l2_active = self._predicates(plan)
        assert depth_active is False
        assert raw_l2_active is True

    def test_dom_only_plan_drives_bucketed_not_raw_l2(self):
        plan = plan_for_strategies(
            [_strategy(_cond("depth", "dom_mid_price"))], mode="precise"
        )
        depth_active, raw_l2_active = self._predicates(plan)
        assert depth_active is True
        assert raw_l2_active is False

    def test_non_depth_plan_drives_neither(self):
        plan = plan_for_strategies([_strategy(_cond("orderflow", "delta"))])
        depth_active, raw_l2_active = self._predicates(plan)
        assert depth_active is False
        assert raw_l2_active is False

    def test_layering_only_plan_never_invokes_bucketed_loader(self, tmp_path, monkeypatch):
        """End-to-end (mocked) proof of scenario (b): with the routing
        predicate wired exactly as the CLI computes it, a layering-only run
        must never call `DataLoader.load_depth` (the bucketed loader) — only
        `DataLoader.iter_raw_l2`."""
        from backend_nautilus.backtest.data_loader import DataLoader
        from backend_nautilus.backtest.engine_runner import (
            feed_depth_for_day_if_active,
            feed_raw_l2_for_day_if_active,
        )

        bucketed_calls: list = []
        raw_l2_calls: list = []
        monkeypatch.setattr(
            DataLoader, "load_depth",
            lambda self, *a, **k: (bucketed_calls.append((a, k)) or []),
        )
        monkeypatch.setattr(
            DataLoader, "iter_raw_l2",
            lambda self, *a, **k: (raw_l2_calls.append((a, k)) or iter(_canned_raw_l2_snapshots(1))),
        )

        plan = plan_for_strategies(
            [_strategy(_cond("depth", "layering_signal"))], mode="precise"
        )
        depth_active, raw_l2_active = self._predicates(plan)

        mock_engine = MagicMock()
        feed_depth_for_day_if_active(
            engine=mock_engine, depth_active=depth_active,
            data_dir=str(tmp_path), symbol="btcusdt", day_str="2026-07-09",
        )
        feed_raw_l2_for_day_if_active(
            engine=mock_engine, raw_l2_active=raw_l2_active,
            data_dir=str(tmp_path), symbol="btcusdt", day_str="2026-07-09",
        )

        assert bucketed_calls == [], "bucketed loader must never fire for a layering-only plan"
        assert len(raw_l2_calls) == 1, "raw-L2 loader must fire exactly once for a layering-only plan"

    def test_non_depth_plan_never_invokes_either_loader(self, tmp_path, monkeypatch):
        from backend_nautilus.backtest.data_loader import DataLoader
        from backend_nautilus.backtest.engine_runner import (
            feed_depth_for_day_if_active,
            feed_raw_l2_for_day_if_active,
        )

        bucketed_calls: list = []
        raw_l2_calls: list = []
        monkeypatch.setattr(
            DataLoader, "load_depth",
            lambda self, *a, **k: (bucketed_calls.append((a, k)) or []),
        )
        monkeypatch.setattr(
            DataLoader, "iter_raw_l2",
            lambda self, *a, **k: (raw_l2_calls.append((a, k)) or iter(())),
        )

        plan = plan_for_strategies([_strategy(_cond("orderflow", "delta"))])
        depth_active, raw_l2_active = self._predicates(plan)

        mock_engine = MagicMock()
        feed_depth_for_day_if_active(
            engine=mock_engine, depth_active=depth_active,
            data_dir=str(tmp_path), symbol="btcusdt", day_str="2026-07-09",
        )
        feed_raw_l2_for_day_if_active(
            engine=mock_engine, raw_l2_active=raw_l2_active,
            data_dir=str(tmp_path), symbol="btcusdt", day_str="2026-07-09",
        )

        assert bucketed_calls == []
        assert raw_l2_calls == []
