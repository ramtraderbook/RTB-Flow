"""Pre-start eligibility never changes the registered composition."""
from dataclasses import FrozenInstanceError

import pytest
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.common.enums import ComponentState
from nautilus_trader.model.identifiers import TraderId

from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS, full_actor_plan
from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.backtest.closed_native_dispatch import eligible_closed_dispatch


@pytest.fixture
def composition(tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
    instrument = make_instrument()
    registry = RegistryAdapter()
    actors, strategy = build_raw_actors_and_strategy(
        registry, tmp_path, instrument.id, 1785542400000, str(tmp_path),
        BacktestConfig(strategy_file=''), actor_plan=full_actor_plan(), cache_build=True)
    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('CLOSED-001')))
    for actor in actors:
        engine.add_actor(actor)
    engine.add_strategy(strategy)
    return engine, actors, strategy, registry, instrument.id


def assess(c, mode='replay', selection=SUPPORTED_NATIVE_SLOTS, first_start_evidence=True):
    engine, actors, strategy, registry, instrument = c
    return eligible_closed_dispatch(engine=engine, composition=mode, selection=selection,
                                    actors=actors, strategy=strategy, registry=registry,
                                    instrument_id=instrument, first_start_evidence=first_start_evidence)


@pytest.mark.parametrize('mode', ['replay', 'cribado'])
def test_owned_full_builder_composition(composition, mode):
    engine, actors, strategy, registry, instrument = composition
    if mode == 'cribado':
        engine.add_actor(BarSnapshotActor(registry, instrument))
    result = assess(composition, mode)
    assert result.reason is None
    assert result.plan.extras._native_slot == 'extras'
    assert result.plan.velocity._native_slot == 'velocity'
    with pytest.raises(FrozenInstanceError):
        result.plan.extras = None


@pytest.mark.parametrize('variant', ['empty', 'mixed', 'live', 'custom', 'missing', 'reordered', 'engine', 'registry', 'instrument', 'slot_identity', 'extra_actor', 'subscriber'])
def test_refusal_is_non_mutating(composition, variant):
    engine, actors, strategy, registry, instrument = composition
    extras = next(a for a in actors if a._native_slot == 'extras')
    velocity = next(a for a in actors if a._native_slot == 'velocity')
    if variant == 'engine':
        velocity._engine = object()
    if variant == 'registry':
        velocity._registry = RegistryAdapter()
    if variant == 'instrument':
        velocity._instrument_id = object()
    if variant == 'slot_identity':
        extras._native_slot, velocity._native_slot = velocity._native_slot, extras._native_slot
        candidate_order = actors.index(extras), actors.index(velocity)
        actors = list(actors)
        actors[candidate_order[0]], actors[candidate_order[1]] = actors[candidate_order[1]], actors[candidate_order[0]]
    if variant == 'extra_actor':
        engine.add_actor(BarSnapshotActor(registry, instrument))
    if variant == 'subscriber':
        extras.msgbus.subscribe('data.trades.*', lambda event: None)
    candidate = list(actors)
    if variant == 'missing': candidate.pop()
    if variant == 'reordered': candidate[0], candidate[1] = candidate[1], candidate[0]
    mode = variant if variant in ('live', 'custom') else 'replay'
    selection = frozenset() if variant == 'empty' else (SUPPORTED_NATIVE_SLOTS - {'velocity'} if variant == 'mixed' else SUPPORTED_NATIVE_SLOTS)
    before = (tuple(engine.trader.actors()), tuple(engine.trader.strategies()), tuple(extras.msgbus.subscriptions()), extras._engine, velocity._engine, dict(registry._store))
    result = assess((engine, candidate, strategy, registry, instrument), mode, selection)
    assert result.plan is None and result.reason
    after = (tuple(engine.trader.actors()), tuple(engine.trader.strategies()), tuple(extras.msgbus.subscriptions()), extras._engine, velocity._engine, dict(registry._store))
    assert after == before


def test_rejects_non_pair_engine_without_mutation(composition):
    engine, actors, strategy, registry, instrument = composition
    other = next(a for a in actors if a._native_slot not in ('extras', 'velocity'))
    other._engine = object()
    before = (tuple(engine.trader.actors()), tuple(engine.trader.strategies()),
              tuple(other.msgbus.subscriptions()), dict(registry._store))
    result = assess(composition)
    assert result.plan is None and result.reason == 'shared engine mismatch'
    assert before == (tuple(engine.trader.actors()), tuple(engine.trader.strategies()),
                      tuple(other.msgbus.subscriptions()), dict(registry._store))


def test_rejects_stopped_actor_without_subscriber_artifact(composition):
    engine, actors, strategy, registry, instrument = composition
    actor = next(a for a in actors if a._native_slot == 'extras')
    actor.start()
    actor.stop()
    for sub in tuple(actor.msgbus.subscriptions()):
        if sub.topic.startswith('data.trades.'):
            actor.msgbus.unsubscribe(sub.topic, sub.handler)
    before = (tuple(engine.trader.actors()), tuple(engine.trader.strategies()),
              tuple(actor.msgbus.subscriptions()), dict(registry._store))
    result = assess(composition)
    assert result.plan is None and result.reason == 'invalid lifecycle'
    assert before == (tuple(engine.trader.actors()), tuple(engine.trader.strategies()),
                      tuple(actor.msgbus.subscriptions()), dict(registry._store))


def test_public_lifecycle_probe(composition):
    engine, actors, strategy, registry, instrument = composition
    snapshot = BarSnapshotActor(registry, instrument)
    engine.add_actor(snapshot)
    assert all(c.state == ComponentState.READY for c in (engine.trader, strategy, *actors, snapshot))
    assert assess(composition, 'cribado', first_start_evidence=False).reason == 'missing first-start evidence'
    actors[0].start()
    actors[0].stop()
    actors[0].reset()
    assert actors[0].state == ComponentState.READY
    assert assess(composition, 'cribado', first_start_evidence=False).reason == 'missing first-start evidence'


def test_slot_map_immutable_and_constructor_preserved(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NATIVE_ACTOR_SLOTS, NativeEngineActor
    with pytest.raises(TypeError): NATIVE_ACTOR_SLOTS['bad'] = 'Bad'
    with pytest.raises(ValueError, match='^unknown native engine slot: bad$'):
        NativeEngineActor(RegistryAdapter(), data_dir=tmp_path, slot='bad')
