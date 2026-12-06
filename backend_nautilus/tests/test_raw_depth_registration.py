"""Registro raw-L2 aditivo, explícito y no promovible de los seis actores."""
from __future__ import annotations

import pytest

from backend_nautilus.backtest.actor_planner import (
    DEPTH_ACTORS, FULL_ACTOR_ORDER, RAW_L2_ACTORS, ActorPlan, PlannerMode,
    plan_for_strategies,
)
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.backtest.nautilus_cache_evaluator import (
    NautilusCacheDepthUnsupportedError, batch_evaluate_from_nautilus_cache,
    evaluate_from_nautilus_cache,
)
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.depth.flipping_actor import KEYS as FLIPPING_KEYS
from backend_nautilus.indicators.depth.ltht_actor import KEYS as LTHT_KEYS
from backend_nautilus.indicators.depth.pulling_actor import PULLING_KEYS
from backend_nautilus.indicators.depth.passive_absorption_actor import KEYS as PASSIVE_KEYS
from backend_nautilus.indicators.depth.pay_movement_actor import KEYS as PAY_KEYS
from backend_nautilus.indicators.depth.spoofing_actor import KEYS as SPOOFING_KEYS
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_actor_planner_layering import _cond, _strategy
from backend_nautilus.tests.test_cache_rejects_layering import _LAYERING_STRATEGY_YAML

FAMILIES = [
    ('PullingActor', PULLING_KEYS), ('SpoofingActor', SPOOFING_KEYS),
    ('FlippingActor', FLIPPING_KEYS), ('LTHTActor', LTHT_KEYS),
    ('PassiveAbsorptionActor', PASSIVE_KEYS), ('PayMovementActor', PAY_KEYS),
]


@pytest.mark.parametrize('actor,keys', FAMILIES)
@pytest.mark.parametrize('mode', list(PlannerMode))
def test_every_published_key_selects_exact_raw_screening_actor(actor, keys, mode):
    for key in keys:
        plan = plan_for_strategies([_strategy(_cond('depth', key))], planner_mode=mode,
                                   include_context=False)
        expected = [*FULL_ACTOR_ORDER, actor] if mode == PlannerMode.COMPAT else [actor]
        assert plan.actors == expected, key
        assert plan.unsupported == []
        assert plan.depth_actor_trust_tiers == {actor: 'SCREENING'}
        assert plan.is_promotable is False
        assert set(plan.actors) & RAW_L2_ACTORS == {actor}
        assert set(plan.actors) & (DEPTH_ACTORS - RAW_L2_ACTORS) == set()


@pytest.mark.parametrize('actor,keys', FAMILIES)
def test_unpublished_suffixed_depth_key_stays_unsupported(actor, keys):
    plan = plan_for_strategies([_strategy(_cond('depth', keys[0], '5m'))],
                               include_context=False)
    assert plan.actors == []
    assert len(plan.unsupported) == 1
    assert plan.is_promotable is False


@pytest.mark.parametrize('actor,keys', FAMILIES)
def test_native_builder_adds_only_requested_raw_actor(actor, keys, tmp_path):
    actors, strategy = build_raw_actors_and_strategy(
        RegistryAdapter(), tmp_path, make_instrument().id, 0, str(tmp_path),
        BacktestConfig(strategy_file='', execution_mode='nautilus_trade_fill'),
        actor_plan=ActorPlan(actors=[actor]),
    )
    assert [type(item).__name__ for item in actors] == [actor]
    assert type(strategy).__name__ == 'YAMLSignalStrategy'


@pytest.mark.parametrize('actor,keys', FAMILIES)
@pytest.mark.parametrize('batch', [False, True])
def test_cache_public_entrypoints_reject_before_reading_or_writing(actor, keys, batch, tmp_path):
    strategies = tmp_path / 'strategies'
    strategies.mkdir()
    strategy_file = strategies / 'probe.yaml'
    strategy_file.write_text(_LAYERING_STRATEGY_YAML.replace('layering_signal', keys[0]),
                             encoding='utf-8')
    cache = tmp_path / 'cache'
    cache.mkdir()
    marker = cache / 'untouched.pkl.gz'
    marker.write_bytes(b'not a cache: must not be opened')
    before = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    evaluate = batch_evaluate_from_nautilus_cache if batch else evaluate_from_nautilus_cache
    with pytest.raises(NautilusCacheDepthUnsupportedError) as error:
        evaluate(['probe'] if batch else 'probe', '2026-07-09', '2026-07-09',
                 strategies_dir=str(strategies), cache_dir=str(cache))
    assert actor in str(error.value)
    after = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    assert after == before


@pytest.mark.parametrize('actor,keys', FAMILIES)
def test_registered_coverage_is_partial_never_ready(actor, keys):
    from backend_nautilus.backtest.coverage_matrix import COVERAGE_ENTRIES, get_ready_families

    entries = [entry for entry in COVERAGE_ENTRIES if entry.actor == actor]
    assert len(entries) == 1
    assert entries[0].status == 'partial'
    assert entries[0].family not in get_ready_families()
    assert entries[0].parity_test == 'test_raw_depth_native_delivery.py'
    assert 'SCREENING' in entries[0].notes


def test_existing_actors_keep_order_ownership_and_canonical_fallback(tmp_path):
    plan = plan_for_strategies([_strategy(_cond('depth', 'layering_signal'),
                                        _cond('depth', 'dom_mid_price'))], include_context=False)
    assert plan.actors == ['DepthSnapshotActor', 'LayeringActor']
    assert plan.depth_actor_trust_tiers == {
        'DepthSnapshotActor': 'SCREENING', 'LayeringActor': 'SCREENING',
    }
    actors, strategy = build_raw_actors_and_strategy(
        RegistryAdapter(), tmp_path, make_instrument().id, 0, str(tmp_path),
        BacktestConfig(strategy_file='', execution_mode='nautilus_trade_fill'),
    )
    from backend_nautilus.backtest.engine_runner import _canonical_actor_name
    assert [_canonical_actor_name(actor) for actor in actors] == list(FULL_ACTOR_ORDER)
    assert type(strategy).__name__ == 'YAMLSignalStrategy'
