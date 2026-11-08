"""Refreshing owns three raw keys; existing stacking/SAT and gates remain intact."""
import pytest

from backend_nautilus.backtest.actor_planner import (
    ActorPlan, FULL_ACTOR_ORDER, PlannerMode, RAW_L2_ACTORS, plan_for_strategies,
)
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.coverage_matrix import COVERAGE_ENTRIES
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.indicators.depth.refreshing_actor import KEYS
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_actor_planner_layering import _cond, _strategy
from backend_nautilus.tests.test_pulling_actor import ID
from backend_nautilus.tests.test_refreshing_actor import deliver, events, values
from backend_nautilus.tests.test_raw_depth_registration import (
    test_cache_public_entrypoints_reject_before_reading_or_writing as check_cache_rejection,
)
from backend_nautilus.tests.test_stacking_actor import _snap_a, _snap_b


@pytest.mark.parametrize('mode', list(PlannerMode))
def test_refreshing_has_one_raw_owner_and_is_not_inert(mode):
    for key in KEYS:
        plan = plan_for_strategies([_strategy(_cond('depth', key))],
                                   planner_mode=mode, include_context=False)
        expected = [*FULL_ACTOR_ORDER, 'RefreshingActor'] if mode == PlannerMode.COMPAT else ['RefreshingActor']
        assert plan.actors == expected
        assert plan.mapped_but_inert == [] and not plan.inert_only_depth_signal
        assert plan.depth_actor_trust_tiers == {'RefreshingActor': 'SCREENING'}
        assert not plan.is_promotable
        assert 'RefreshingActor' in RAW_L2_ACTORS


@pytest.mark.parametrize('batch', [False, True])
def test_refreshing_cache_calls_reject_without_mutation(batch, tmp_path):
    check_cache_rejection('RefreshingActor', KEYS, batch, tmp_path)


def build(tmp_path, registry, actors, **kwargs):
    return build_raw_actors_and_strategy(
        registry, tmp_path, ID, 0, str(tmp_path),
        BacktestConfig(strategy_file='', execution_mode='nautilus_trade_fill'),
        actor_plan=ActorPlan(actors=actors), **kwargs)[0]


def test_mixed_builder_assigns_one_writer_and_keeps_stacking_sat(tmp_path, caplog):
    registry = RegistryAdapter()
    actors = build(tmp_path, registry, ['StackingActor', 'RefreshingActor'])
    assert [type(a).__name__ for a in actors] == ['StackingActor', 'RefreshingActor']
    stacking, refreshing = actors
    for event in events(): deliver(refreshing, event)
    before = values(registry)
    assert before['refreshing_active'] is True
    stacking.on_data(_snap_a(1000))
    stacking.on_data(_snap_b(2000))
    assert values(registry) == before
    assert registry.get('sat_on_bid') is True
    assert registry.get('sat_on_offer') is True
    assert registry.get('stacking_bid_volume_5m') == 2
    assert registry.get('stacking_ask_volume_5m') == 2
    assert not any('refreshing_levels/refreshing_active/refreshing_side unavailable'
                   in row.message for row in caplog.records)


def test_trade_parity_import_preserves_logging_configuration(caplog):
    import logging
    import runpy
    import sys
    from pathlib import Path

    root = logging.getLogger()
    root_state = root.level, tuple(root.handlers)
    indicators = logging.getLogger('backend_nautilus.indicators')
    signals = logging.getLogger('signals')
    with caplog.at_level(logging.WARNING, logger=indicators.name), \
            caplog.at_level(logging.INFO, logger=signals.name):
        original_path = sys.path[:]
        try:
            runpy.run_path(str(Path(__file__).with_name('test_trade_parity.py')))
        finally:
            sys.path[:] = original_path
        assert indicators.level == logging.WARNING
        assert signals.level == logging.INFO
        assert (root.level, tuple(root.handlers)) == root_state


@pytest.mark.parametrize('parent_level', ['WARNING', 'CRITICAL'])
def test_stacking_only_builder_preserves_unavailable_keys_and_warning(tmp_path, caplog, parent_level):
    with (
        caplog.at_level(parent_level, logger='backend_nautilus.indicators'),
        caplog.at_level('WARNING', logger='backend_nautilus.indicators.depth.stacking_actor'),
    ):
        registry = RegistryAdapter()
        stacking, = build(tmp_path, registry, ['StackingActor'])
        stacking.on_data(_snap_a(1000))
        stacking.on_data(_snap_b(2000))
        assert values(registry) == dict.fromkeys(KEYS)
        assert registry.get('sat_on_bid') is True
        assert registry.get('sat_on_offer') is True
        assert sum('refreshing_levels/refreshing_active/refreshing_side unavailable'
                   in row.message for row in caplog.records) == 1


def test_builder_refuses_refreshing_in_live_trading_even_with_layering_override(tmp_path):
    with pytest.raises(ValueError, match='^RefreshingActor is observation-only in live mode$'):
        build(tmp_path, RegistryAdapter(), ['RefreshingActor'],
              live_mode=True, force_layering_actor=True)


def test_refreshing_coverage_is_partial_and_unknown_suffix_is_unsupported():
    rows = [row for row in COVERAGE_ENTRIES if row.actor == 'RefreshingActor']
    assert len(rows) == 1
    assert rows[0].status == 'partial'
    assert rows[0].parity_test == 'test_refreshing_native_delivery.py'
    assert 'SCREENING' in rows[0].notes
    plan = plan_for_strategies([_strategy(_cond('depth', 'refreshing_active', '5m'))],
                               include_context=False)
    assert plan.actors == [] and len(plan.unsupported) == 1
