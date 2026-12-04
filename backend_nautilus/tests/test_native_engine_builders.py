"""Both actor builders share one engine for partial native selections."""
import random
from types import SimpleNamespace

import pytest
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest import engine_runner
from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER, SUPPORTED_NATIVE_SLOTS
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.indicators import native_engine_actor as host
from backend_nautilus.registry.adapter import RegistryAdapter


def test_funding_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.general.funding_actor import FundingActor
    assert 'funding' in SUPPORTED_NATIVE_SLOTS
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_funding_actor(RegistryAdapter(), tmp_path), FundingActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'funding')
    native = engine_runner._make_funding_actor(RegistryAdapter(), tmp_path)
    assert native._native_slot == 'funding'
    assert engine_runner._canonical_actor_name(native) == 'FundingActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_oi_tracker_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_oi_tracker_actor(RegistryAdapter(), tmp_path, 1), OITrackerActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'oi_tracker')
    native = engine_runner._make_oi_tracker_actor(RegistryAdapter(), tmp_path, 1)
    assert native._native_slot == 'oi_tracker'
    assert engine_runner._canonical_actor_name(native) == 'OITrackerActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_general_accumulators_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
    assert 'general_accumulators' in SUPPORTED_NATIVE_SLOTS
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_general_accumulators_actor(RegistryAdapter(), tmp_path, 1), GeneralAccumulatorsActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'general_accumulators')
    native = engine_runner._make_general_accumulators_actor(RegistryAdapter(), tmp_path, 1)
    assert native._native_slot == 'general_accumulators'
    assert engine_runner._canonical_actor_name(native) == 'GeneralAccumulatorsActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_vwap_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.general.vwap_actor import VWAPActor
    assert 'vwap' in SUPPORTED_NATIVE_SLOTS
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_vwap_actor(RegistryAdapter(), tmp_path, 1), VWAPActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'vwap')
    native = engine_runner._make_vwap_actor(RegistryAdapter(), tmp_path, 1)
    assert native._native_slot == 'vwap'
    assert engine_runner._canonical_actor_name(native) == 'VWAPActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_cvd_is_a_supported_native_slot():
    assert 'cvd' in SUPPORTED_NATIVE_SLOTS


def test_delta_is_a_supported_native_slot():
    assert 'delta' in SUPPORTED_NATIVE_SLOTS


def test_flow_ema_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.orderflow.flow_ema_actor import FlowEmaActor
    instrument = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_flow_ema_actor(RegistryAdapter(), tmp_path, instrument), FlowEmaActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'flow_ema')
    native = engine_runner._make_flow_ema_actor(RegistryAdapter(), tmp_path, instrument)
    assert native._native_slot == 'flow_ema'
    assert engine_runner._canonical_actor_name(native) == 'FlowEmaActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_velocity_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.orderflow.trade_velocity_actor import TradeVelocityActor
    assert 'velocity' in SUPPORTED_NATIVE_SLOTS
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_velocity_actor(RegistryAdapter(), tmp_path), TradeVelocityActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'velocity')
    native = engine_runner._make_velocity_actor(RegistryAdapter(), tmp_path)
    assert native._native_slot == 'velocity'
    assert engine_runner._canonical_actor_name(native) == 'TradeVelocityActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_extras_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import AggTradeOrderFlowExtrasActor
    assert 'extras' in SUPPORTED_NATIVE_SLOTS
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_extras_actor(RegistryAdapter(), tmp_path), AggTradeOrderFlowExtrasActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'extras')
    native = engine_runner._make_extras_actor(RegistryAdapter(), tmp_path)
    assert native._native_slot == 'extras'
    assert engine_runner._canonical_actor_name(native) == 'AggTradeOrderFlowExtrasActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_level_rejection_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    assert 'level_rejection' in SUPPORTED_NATIVE_SLOTS
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_level_rejection_actor(RegistryAdapter(), tmp_path), LevelRejectionActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'level_rejection')
    native = engine_runner._make_level_rejection_actor(RegistryAdapter(), tmp_path)
    assert native._native_slot == 'level_rejection'
    assert engine_runner._canonical_actor_name(native) == 'LevelRejectionActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_absorption_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor
    assert 'absorption' in SUPPORTED_NATIVE_SLOTS
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_absorption_actor(RegistryAdapter(), tmp_path, 1), AbsorptionActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'absorption')
    native = engine_runner._make_absorption_actor(RegistryAdapter(), tmp_path, 1)
    assert native._native_slot == 'absorption'
    assert engine_runner._canonical_actor_name(native) == 'AbsorptionActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_flow_confluence_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.orderflow.flow_confluence_actor import FlowConfluenceActor
    assert 'flow_confluence' in SUPPORTED_NATIVE_SLOTS
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_flow_confluence_actor(RegistryAdapter(), tmp_path), FlowConfluenceActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'flow_confluence')
    native = engine_runner._make_flow_confluence_actor(RegistryAdapter(), tmp_path)
    assert native._native_slot == 'flow_confluence'
    assert engine_runner._canonical_actor_name(native) == 'FlowConfluenceActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_trapped_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.orderflow.trapped_actor import TrappedActor
    assert 'trapped' in SUPPORTED_NATIVE_SLOTS
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_trapped_actor(RegistryAdapter(), tmp_path), TrappedActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'trapped')
    native = engine_runner._make_trapped_actor(RegistryAdapter(), tmp_path)
    assert native._native_slot == 'trapped'
    assert engine_runner._canonical_actor_name(native) == 'TrappedActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_imbalance_is_a_supported_native_slot():
    assert 'imbalance' in SUPPORTED_NATIVE_SLOTS


def test_imbalance_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_imbalance_actor(RegistryAdapter(), tmp_path, 1, None), ImbalanceActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'imbalance')
    native = engine_runner._make_imbalance_actor(RegistryAdapter(), tmp_path, 1, None)
    assert native._native_slot == 'imbalance'
    assert engine_runner._canonical_actor_name(native) == 'ImbalanceActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def test_delta_factory_switch_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    python_hash = _compute_hash_for_backend_nautilus()
    assert isinstance(engine_runner._make_delta_actor(RegistryAdapter(), tmp_path, 1), DeltaActor)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'delta')
    native = engine_runner._make_delta_actor(RegistryAdapter(), tmp_path, 1)
    assert native._native_slot == 'delta'
    assert engine_runner._canonical_actor_name(native) == 'DeltaActor'
    assert _compute_hash_for_backend_nautilus() != python_hash


def _representative_selections():
    actor_slots = {
        'NetPositionsActor': 'net_positions', 'FundingActor': 'funding', 'VWAPActor': 'vwap', 'OHLCVActor': 'ohlcv', 'PriceLevelsActor': 'price_levels',
        'AggressiveOrderTrackerActor': 'aggressive', 'VwapMultiperiodActor': 'vwap_multiperiod',
        'VolumeProfileActor': 'volume_profile', 'BarStatsActor': 'bar_stats', 'GeneralAccumulatorsActor': 'general_accumulators', 'OITrackerActor': 'oi_tracker',
        'FootprintActor': 'footprint', 'SweepActor': 'sweep', 'CVDActor': 'cvd',
        'DeltaActor': 'delta', 'OISignalsActor': 'oi_signals', 'ChangepointActor': 'changepoint', 'FlowEmaActor': 'flow_ema', 'ImbalanceActor': 'imbalance', 'AbsorptionActor': 'absorption',
        'AggTradeOrderFlowExtrasActor': 'extras', 'TradeVelocityActor': 'velocity',
        'LevelRejectionActor': 'level_rejection', 'TrappedActor': 'trapped',
        'FlowConfluenceActor': 'flow_confluence', 'LiquidationActor': 'liquidation',
        'TechnicalIndicatorsActor': 'technical',
    }
    ordered = [actor_slots[name] for name in FULL_ACTOR_ORDER if name in actor_slots]
    assert set(ordered) == SUPPORTED_NATIVE_SLOTS
    groups = [(slot,) for slot in ordered]
    groups += list(zip(ordered, ordered[1:]))
    groups.append(tuple(ordered))
    groups += [tuple(s for s in ordered if s != slot) for slot in ordered]
    rng = random.Random(30309)
    for _ in range(64):
        mask = rng.randrange(1, 1 << len(ordered))
        groups.append(tuple(slot for i, slot in enumerate(ordered) if mask & (1 << i)))
    return ordered, [','.join(group) for group in groups]


def test_representative_selections_cover_required_groups():
    ordered, subsets = _representative_selections()
    assert set(ordered) == SUPPORTED_NATIVE_SLOTS
    assert len(ordered) == len(SUPPORTED_NATIVE_SLOTS)
    groups = {frozenset(s.split(',')) for s in subsets}
    assert all(frozenset([slot]) in groups for slot in ordered)
    assert all(frozenset(pair) in groups for pair in zip(ordered, ordered[1:]))
    assert frozenset(('delta', 'changepoint')) in groups
    assert frozenset(ordered) in groups
    assert all(frozenset(ordered) - {slot} in groups for slot in ordered)
    assert len(subsets) == len(ordered) * 2 + len(ordered) - 1 + 1 + 64
    assert _representative_selections() == (ordered, subsets)


@pytest.mark.parametrize('selection', _representative_selections()[1])
@pytest.mark.parametrize('builder', ['registered', 'raw'])
def test_builder_shares_one_engine(monkeypatch, tmp_path, selection, builder):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', selection)
    real_load = host.load_native
    created = []
    def load(*args):
        module = real_load(*args)
        def make():
            value = module.IndicatorEngine()
            created.append(value)
            return value
        return SimpleNamespace(IndicatorEngine=make)
    monkeypatch.setattr(host, 'load_native', load)
    instrument_id = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')
    if builder == 'registered':
        # The bus-only actor is deliberately absent from tick/bar routing lists.
        bus_actors = []
        make_flow = engine_runner._make_flow_ema_actor
        def capture_flow(*args, **kwargs):
            actor = make_flow(*args, **kwargs)
            bus_actors.append(actor)
            return actor
        monkeypatch.setattr(engine_runner, '_make_flow_ema_actor', capture_flow)
        _, bars, ticks = engine_runner.build_registry_and_actors(tmp_path, 1785542400000, instrument_id)
        actors = bars + ticks + bus_actors
    else:
        actors, _ = engine_runner.build_raw_actors_and_strategy(
            RegistryAdapter(), tmp_path, instrument_id, 1785542400000, str(tmp_path), BacktestConfig(strategy_file=''))
    native = [a for a in actors if isinstance(a, host.NativeEngineActor)]
    assert {a._native_slot for a in native} == set(selection.split(','))
    assert len(created) == 1
    assert all(a._engine is created[0] for a in native)
