from __future__ import annotations

import pytest


def _bound(tmp_path):
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.tests.test_l2_manifest import _write_producer_bundle

    bundle, authority, _ = _write_producer_bundle(
        tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml"
    )
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    registry = RegistryAdapter()
    actors, composition = build_raw_actors_and_strategy(
        registry, None, None, 10, None, object(), validated_l2=context
    )
    return registry, actors, composition


def test_l2_binder_constructs_exact_preloaded_native_config_without_discovery(tmp_path):
    from backend_nautilus.backtest.engine_runner import bind_l2_composition

    registry, actors, composition = _bound(tmp_path)
    strategy = bind_l2_composition(composition, actors, registry)
    cfg, execution = strategy._config, composition.context.execution_identity

    from backend_nautilus.backtest.engine_runner import _canonical_actor_name
    assert [_canonical_actor_name(actor) for actor in actors] == [
        "OHLCVActor", "TechnicalIndicatorsActor"
    ]
    assert cfg.execution_mode == "nautilus_l2_fill"
    assert cfg.preloaded_strategies is composition.loaded_strategy.strategies
    assert cfg.l2_execution_identity is execution
    assert (cfg.l2_instrument_id, cfg.l2_venue) == ("BTCUSDT-PERP.BINANCE", "BINANCE")
    assert (cfg.backtest_config.maker_fee, cfg.backtest_config.taker_fee) == (
        execution["maker_fee"], execution["taker_fee"],
    )
    assert (cfg.backtest_config.sizing_mode_override, cfg.backtest_config.fixed_usd_amount_override) == (
        execution["sizing"]["mode"], execution["sizing"]["value"],
    )
    assert cfg.l2_execution_identity["bracket"] is execution["bracket"]
    assert cfg.l2_execution_identity["base_latency_ms"] == execution["base_latency_ms"]


def test_l2_binder_rejects_forged_composition_actor_order_and_registry(tmp_path):
    from backend_nautilus.backtest.engine_runner import BoundL2Composition, bind_l2_composition
    from backend_nautilus.registry.adapter import RegistryAdapter

    registry, actors, composition = _bound(tmp_path)
    with pytest.raises(ValueError, match="bound L2 composition"):
        BoundL2Composition(composition.context, composition.loaded_strategy, composition.actor_plan)
    for bad_actors, bad_registry in ((actors[::-1], registry), (actors, RegistryAdapter())):
        with pytest.raises(ValueError, match="bound L2"):
            bind_l2_composition(composition, bad_actors, bad_registry)


def test_l2_on_start_admits_only_exact_binder_config_and_never_discovers(tmp_path, monkeypatch):
    from backend_nautilus.backtest.engine_runner import bind_l2_composition
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig

    registry, actors, composition = _bound(tmp_path)
    strategy = bind_l2_composition(composition, actors, registry)
    monkeypatch.setattr(strategy, "subscribe_bars", lambda *_: None)
    monkeypatch.setattr(strategy, "subscribe_trade_ticks", lambda *_: None)
    monkeypatch.setattr(
        "backend_nautilus.signals.yaml_signal_strategy.load_strategies",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("discovery")),
    )
    strategy.on_start()
    assert strategy._sim is None
    assert strategy._strategies is composition.loaded_strategy.strategies

    forged = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir="ignored", registry=registry, execution_mode="nautilus_l2_fill",
        preloaded_strategies=composition.loaded_strategy.strategies,
    ))
    for candidate in (forged, strategy):
        monkeypatch.setattr(candidate, "subscribe_bars", lambda *_: None)
        monkeypatch.setattr(candidate, "subscribe_trade_ticks", lambda *_: None)
    with pytest.raises(NotImplementedError, match="nautilus_l2_fill"):
        forged.on_start()

    strategy._config.preloaded_strategies = {}
    with pytest.raises(ValueError, match="binding"):
        strategy.on_start()
    strategy._config.preloaded_strategies = composition.loaded_strategy.strategies
    strategy._config.backtest_config.maker_fee = 0.0
    with pytest.raises(ValueError, match="binding"):
        strategy.on_start()


def test_disabled_bound_fixture_keeps_bypassed_evaluation_authority(tmp_path):
    from backend_nautilus.backtest.engine_runner import bind_l2_composition
    from backend_nautilus.signals.models import MacroEntryDecision
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

    registry, actors, composition = _bound(tmp_path)
    strategy = bind_l2_composition(composition, actors, registry)

    class Bridge:
        def get_module(self, name): return object() if name in {"technical", "general"} else None
        def get(self, module, indicator):
            return 50_000.0 if (module, indicator) == ("general", "ohlcv_close") else 55.0

    loaded = next(iter(strategy._config.preloaded_strategies.values()))
    result = TriggerEvaluator(Bridge()).evaluate_strategy(loaded, None, 1_000.0)
    assert result.macro_entry_decision is MacroEntryDecision.BYPASSED


def _start_without_kernel(strategy, monkeypatch):
    monkeypatch.setattr(strategy, "subscribe_bars", lambda *_: None)
    monkeypatch.setattr(strategy, "subscribe_trade_ticks", lambda *_: None)
    monkeypatch.setattr(
        "backend_nautilus.signals.yaml_signal_strategy.load_strategies",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("discovery")),
    )


def test_l2_admission_cannot_be_reissued_for_a_copied_or_reconstructed_config(tmp_path, monkeypatch):
    import copy
    from backend_nautilus.backtest.engine_runner import bind_l2_composition
    from backend_nautilus.signals import yaml_signal_strategy
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    registry, actors, composition = _bound(tmp_path)
    admitted = bind_l2_composition(composition, actors, registry)
    forged = copy.copy(admitted._config)
    assert not hasattr(yaml_signal_strategy, "_admit_l2_config")
    with pytest.raises(ValueError, match="capability"):
        admitted._config.l2_binding_capability._bind(forged, object())
    forged_strategy = YAMLSignalStrategy(forged)
    _start_without_kernel(forged_strategy, monkeypatch)
    with pytest.raises((ValueError, NotImplementedError), match="L2|binding|nautilus_l2_fill"):
        forged_strategy.on_start()
    try:
        deep_forged = copy.deepcopy(admitted._config)
    except TypeError:
        return  # MappingProxy-backed authority is itself non-copyable.
    deep_strategy = YAMLSignalStrategy(deep_forged)
    _start_without_kernel(deep_strategy, monkeypatch)
    with pytest.raises((ValueError, NotImplementedError), match="L2|binding|nautilus_l2_fill"):
        deep_strategy.on_start()


def test_l2_admission_snapshot_rejects_actor_registry_and_capability_mutation(tmp_path, monkeypatch):
    from backend_nautilus.backtest.engine_runner import bind_l2_composition

    registry, actors, composition = _bound(tmp_path)
    strategy = bind_l2_composition(composition, actors, registry)
    actors[0]._registry = object()
    _start_without_kernel(strategy, monkeypatch)
    with pytest.raises((ValueError, NotImplementedError), match="L2|binding|nautilus_l2_fill"):
        strategy.on_start()


def test_l2_binding_capabilities_are_instance_isolated_and_weak(tmp_path):
    import gc
    import weakref
    from backend_nautilus.backtest.engine_runner import bind_l2_composition

    registry, actors, composition = _bound(tmp_path)
    first = bind_l2_composition(composition, actors, registry)
    second = bind_l2_composition(composition, actors, registry)
    assert first._config.l2_binding_capability is not second._config.l2_binding_capability
    capability = first._config.l2_binding_capability
    config_ref = weakref.ref(first._config)
    del first
    gc.collect()
    assert config_ref() is None
    assert capability.bound_config() is None


@pytest.mark.parametrize("mutation", [
    lambda cfg, actors: setattr(cfg, "l2_actor_instances", tuple(reversed(actors))),
    lambda cfg, actors: setattr(cfg, "l2_binding_capability", object()),
    lambda cfg, actors: setattr(cfg, "execution_mode", "compat_fixed_slippage"),
    lambda cfg, actors: delattr(cfg, "l2_venue"),
])
def test_l2_binding_rejects_retained_reference_replacement_or_deletion(tmp_path, monkeypatch, mutation):
    from backend_nautilus.backtest.engine_runner import bind_l2_composition

    registry, actors, composition = _bound(tmp_path)
    strategy = bind_l2_composition(composition, actors, registry)
    mutation(strategy._config, actors)
    _start_without_kernel(strategy, monkeypatch)
    with pytest.raises((ValueError, NotImplementedError), match="L2|binding|nautilus_l2_fill"):
        strategy.on_start()


def test_l2_capability_is_not_module_constructible_or_serializable(tmp_path):
    import copy
    import pickle
    from backend_nautilus.backtest import engine_runner
    from backend_nautilus.backtest.engine_runner import bind_l2_composition

    registry, actors, composition = _bound(tmp_path)
    capability = bind_l2_composition(composition, actors, registry)._config.l2_binding_capability
    assert not hasattr(engine_runner, "_L2BindingCapability")
    assert not hasattr(engine_runner, "_L2_BINDING_CAPABILITY_ISSUER")
    for operation in (lambda: copy.copy(capability), lambda: copy.deepcopy(capability), lambda: pickle.dumps(capability), lambda: type(capability)(composition, tuple(actors), object())):
        with pytest.raises((TypeError, ValueError)):
            operation()
