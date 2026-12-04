"""engine_runner — Shared Nautilus Actor wireup for backtesting.

Extracted from _ab_capture_new.py so that:
  - scripts/run_backtest_nautilus.py (CLI)
  - backend_nautilus/tests/* (A/B harnesses)

...can share the same wiring code without duplication.

Currently wires 27 actors: 10 General + 16 OrderFlow + 1 Technical + Strategy.

Usage:
    from backend_nautilus.backtest.engine_runner import (
        build_registry_and_actors,
        build_strategy,
        run_replay_loop,
        NautilusRunResult,
    )

    registry, actors_with_bar, actors_tick = build_registry_and_actors(
        data_dir=DATA_DIR,
        replay_start_ms=REPLAY_START_MS,
        instrument_id=INSTRUMENT_ID,
        trader_id="CLI-001",
    )

    strat = build_strategy(
        registry=registry,
        instrument_id=INSTRUMENT_ID,
        strategies_dir=STRAT_DIR,
        backtest_config=config,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
    )

    result = run_replay_loop(
        df_trades=df,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
        instrument_id=INSTRUMENT_ID,
        strategy=strat,
        verbose=True,
    )

    trades = result.trade_history
    signals = result.signals
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from nautilus_trader.common.actor import Actor

from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER

if TYPE_CHECKING:
    from backend_nautilus.backtest.actor_planner import ActorPlan
    from backend_nautilus.backtest.l2_manifest import ValidatedL2Context
    from backend_nautilus.signals.strategy_loader import LoadedStrategy

logger = logging.getLogger(__name__)
_BOUND_L2_COMPOSITION_PROVENANCE = object()


def _make_ohlcv_actor(registry, data_dir=None, engine=None):
    """Select the OHLCV slot without changing its canonical plan name."""
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "ohlcv" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, engine=engine, **({"data_dir": data_dir} if data_dir is not None else {}))
    else:
        from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
        cls = OHLCVActor
    return cls(registry=registry, **({"data_dir": data_dir} if data_dir is not None else {}))


def _make_bar_stats_actor(registry, data_dir, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "bar_stats" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="bar_stats", engine=engine)
    from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor
    return BarStatsActor(registry=registry, data_dir=data_dir)


def _make_price_levels_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "price_levels" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="price_levels", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsActor
    return PriceLevelsActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms)


def _make_volume_profile_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "volume_profile" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="volume_profile", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.general.volume_profile_actor import VolumeProfileActor
    return VolumeProfileActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms)


def _make_technical_actor(registry, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "technical" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, slot="technical", engine=engine)
    from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
    return TechnicalIndicatorsActor(registry=registry)


def _make_liquidation_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "liquidation" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="liquidation", replay_start_ms=replay_start_ms, engine=engine)
    from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor
    return LiquidationActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms)


def _make_net_positions_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "net_positions" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="net_positions", replay_start_ms=replay_start_ms, engine=engine)
    from backend_nautilus.indicators.general.net_positions_actor import NetPositionsActor
    return NetPositionsActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms)


def _make_funding_actor(registry, data_dir, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "funding" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="funding", engine=engine)
    from backend_nautilus.indicators.general.funding_actor import FundingActor
    return FundingActor(registry=registry, data_dir=data_dir)


def _make_oi_tracker_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "oi_tracker" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="oi_tracker", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
    return OITrackerActor(registry=registry, data_dir=data_dir, date_from_ms=replay_start_ms)


def _make_general_accumulators_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "general_accumulators" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="general_accumulators", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
    return GeneralAccumulatorsActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms)


def _make_vwap_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "vwap" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="vwap", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.general.vwap_actor import VWAPActor
    return VWAPActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms)


def _make_vwap_multiperiod_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "vwap_multiperiod" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="vwap_multiperiod", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.general.vwap_multiperiod_actor import VwapMultiperiodActor
    return VwapMultiperiodActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms)


def _make_cvd_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "cvd" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="cvd", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
    return CVDActor(registry=registry, data_dir=data_dir, strict_warmup=False, replay_start_ms=replay_start_ms)


def _make_delta_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "delta" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="delta", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
    return DeltaActor(registry=registry, data_dir=data_dir, strict_warmup=False, replay_start_ms=replay_start_ms)


def _make_level_rejection_actor(registry, data_dir, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "level_rejection" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="level_rejection", engine=engine)
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    return LevelRejectionActor(registry=registry, data_dir=data_dir, strict_warmup=False)


def _make_flow_confluence_actor(registry, data_dir, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "flow_confluence" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="flow_confluence", engine=engine)
    from backend_nautilus.indicators.orderflow.flow_confluence_actor import FlowConfluenceActor
    return FlowConfluenceActor(registry=registry)


def _make_oi_signals_actor(registry, data_dir, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "oi_signals" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="oi_signals", engine=engine)
    from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
    return OISignalsActor(registry=registry, data_dir=data_dir, strict_warmup=False)


def _make_changepoint_actor(registry, data_dir, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "changepoint" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="changepoint", engine=engine)
    from backend_nautilus.indicators.orderflow.changepoint_actor import ChangepointActor
    return ChangepointActor(registry=registry, strict_warmup=False)


def _make_trapped_actor(registry, data_dir, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "trapped" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="trapped", engine=engine)
    from backend_nautilus.indicators.orderflow.trapped_actor import TrappedActor
    return TrappedActor(registry=registry, data_dir=data_dir)


def _make_absorption_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "absorption" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="absorption", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor
    return AbsorptionActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms)


def _make_imbalance_actor(registry, data_dir, replay_start_ms, imbalance_warmup_trades, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "imbalance" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="imbalance", engine=engine,
                                 replay_start_ms=replay_start_ms, imbalance_warmup_trades=imbalance_warmup_trades)
    from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor
    return ImbalanceActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms,
                          imbalance_warmup_trades=imbalance_warmup_trades)


def _make_flow_ema_actor(registry, data_dir, instrument_id, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "flow_ema" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="flow_ema", engine=engine)
    from backend_nautilus.indicators.orderflow.flow_ema_actor import FlowEmaActor
    return FlowEmaActor(registry=registry, instrument_id=instrument_id)


def _make_velocity_actor(registry, data_dir, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "velocity" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="velocity", engine=engine)
    from backend_nautilus.indicators.orderflow.trade_velocity_actor import TradeVelocityActor
    return TradeVelocityActor(registry=registry)


def _make_extras_actor(registry, data_dir, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "extras" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="extras", engine=engine)
    from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import AggTradeOrderFlowExtrasActor
    return AggTradeOrderFlowExtrasActor(registry=registry, data_dir=data_dir)


def _make_sweep_actor(registry, data_dir, engine=None, replay_start_ms=0):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "sweep" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="sweep", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.orderflow.sweep_actor import SweepActor
    return SweepActor(registry=registry, data_dir=data_dir)


def _make_footprint_actor(registry, data_dir, replay_start_ms, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "footprint" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="footprint", engine=engine, replay_start_ms=replay_start_ms)
    from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor
    return FootprintActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms)


def _make_aggressive_actor(registry, data_dir, engine=None):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "aggressive" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return NativeEngineActor(registry=registry, data_dir=data_dir, slot="aggressive", engine=engine)
    from backend_nautilus.indicators.orderflow.aggressive_actor import AggressiveOrderTrackerActor
    return AggressiveOrderTrackerActor(registry=registry, data_dir=data_dir, strict_warmup=False)


def _is_selected_ohlcv_actor(actor):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "ohlcv" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return type(actor) is NativeEngineActor and actor._native_slot == "ohlcv"
    from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
    return type(actor) is OHLCVActor


def _is_selected_technical_actor(actor):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if "technical" in native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        return type(actor) is NativeEngineActor and actor._native_slot == "technical"
    from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
    return type(actor) is TechnicalIndicatorsActor


def _canonical_actor_name(actor):
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    selection = native_engine_selection()
    if "technical" in selection or "liquidation" in selection or "oi_signals" in selection or "net_positions" in selection or "funding" in selection or "oi_tracker" in selection or "general_accumulators" in selection or "vwap" in selection or "price_levels" in selection or "aggressive" in selection or "vwap_multiperiod" in selection or "volume_profile" in selection or "bar_stats" in selection or "footprint" in selection or "sweep" in selection or "cvd" in selection or "delta" in selection or "imbalance" in selection or "absorption" in selection or "extras" in selection or "velocity" in selection or "flow_ema" in selection or "level_rejection" in selection or "trapped" in selection or "changepoint" in selection or "flow_confluence" in selection:
        from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
        if type(actor) is NativeEngineActor:
            if actor._native_slot == "technical" and "technical" in selection:
                return "TechnicalIndicatorsActor"
            if actor._native_slot == "liquidation" and "liquidation" in selection:
                return "LiquidationActor"
            if actor._native_slot == "net_positions" and "net_positions" in selection:
                return "NetPositionsActor"
            if actor._native_slot == "funding" and "funding" in selection:
                return "FundingActor"
            if actor._native_slot == "oi_tracker" and "oi_tracker" in selection:
                return "OITrackerActor"
            if actor._native_slot == "general_accumulators" and "general_accumulators" in selection:
                return "GeneralAccumulatorsActor"
            if actor._native_slot == "vwap" and "vwap" in selection:
                return "VWAPActor"
            if actor._native_slot == "flow_confluence" and "flow_confluence" in selection:
                return "FlowConfluenceActor"
            if actor._native_slot == "trapped" and "trapped" in selection:
                return "TrappedActor"
            if actor._native_slot == "oi_signals" and "oi_signals" in selection:
                return "OISignalsActor"
            if actor._native_slot == "changepoint" and "changepoint" in selection:
                return "ChangepointActor"
            if actor._native_slot == "level_rejection" and "level_rejection" in selection:
                return "LevelRejectionActor"
            if actor._native_slot == "flow_ema" and "flow_ema" in selection:
                return "FlowEmaActor"
            if actor._native_slot == "velocity" and "velocity" in selection:
                return "TradeVelocityActor"
            if actor._native_slot == "extras" and "extras" in selection:
                return "AggTradeOrderFlowExtrasActor"
            if actor._native_slot == "absorption" and "absorption" in selection:
                return "AbsorptionActor"
            if actor._native_slot == "imbalance" and "imbalance" in selection:
                return "ImbalanceActor"
            if actor._native_slot == "delta" and "delta" in selection:
                return "DeltaActor"
            if actor._native_slot == "cvd" and "cvd" in selection:
                return "CVDActor"
            if actor._native_slot == "sweep" and "sweep" in selection:
                return "SweepActor"
            if actor._native_slot == "footprint" and "footprint" in selection:
                return "FootprintActor"
            if actor._native_slot == "bar_stats" and "bar_stats" in selection:
                return "BarStatsActor"
            if actor._native_slot == "price_levels" and "price_levels" in selection:
                return "PriceLevelsActor"
            if actor._native_slot == "aggressive" and "aggressive" in selection:
                return "AggressiveOrderTrackerActor"
            if actor._native_slot == "vwap_multiperiod" and "vwap_multiperiod" in selection:
                return "VwapMultiperiodActor"
            if actor._native_slot == "volume_profile" and "volume_profile" in selection:
                return "VolumeProfileActor"
    if _is_selected_ohlcv_actor(actor):
        return "OHLCVActor"
    return type(actor).__name__

# Canonical construction order for build_raw_actors_and_strategy's
# actor_factories — kept as a standalone constant (not derived from the
# factory list itself) so a test can assert the two stay in sync without
# instantiating any Nautilus objects. Must always equal FULL_ACTOR_ORDER
# (backend_nautilus/backtest/actor_planner.py) — see _assert_canonical_actor_set.
_RAW_ACTOR_FACTORY_NAMES: tuple[str, ...] = (
    "VWAPActor",
    "OHLCVActor",
    "BarStatsActor",
    "GeneralAccumulatorsActor",
    "OITrackerActor",
    "VolumeProfileActor",
    "VwapMultiperiodActor",
    "PriceLevelsActor",
    "FundingActor",
    "NetPositionsActor",
    "CVDActor",
    "DeltaActor",
    "ChangepointActor",
    "FlowEmaActor",
    "AggressiveOrderTrackerActor",
    "AbsorptionActor",
    "ImbalanceActor",
    "TrappedActor",
    "SweepActor",
    "FootprintActor",
    "AggTradeOrderFlowExtrasActor",
    "TradeVelocityActor",
    "LevelRejectionActor",
    "FlowConfluenceActor",
    "OISignalsActor",
    "LiquidationActor",
    "TechnicalIndicatorsActor",
)


@dataclass(frozen=True)
class BoundL2Composition:
    """Pre-engine handoff containing only validator-bound authority."""
    context: ValidatedL2Context
    loaded_strategy: LoadedStrategy
    actor_plan: ActorPlan
    _provenance: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._provenance is not _BOUND_L2_COMPOSITION_PROVENANCE:
            raise ValueError("bound L2 composition identity is invalid")


def bind_l2_composition(
    composition: BoundL2Composition, actors: list[Any], registry: Any,
) -> Any:
    """Construct the sole validated L2 strategy handoff; no engine is run here."""
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
    from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig
    issuer = object()

    class Capability:
        __slots__ = ("_actors", "_composition", "_config_ref", "_snapshot")
        def __init__(self, bound, bound_actors, token):
            if token is not issuer: raise ValueError("L2 binding capability issuer is invalid")
            self._composition, self._actors, self._config_ref, self._snapshot = bound, bound_actors, None, None
        def __copy__(self): raise TypeError("L2 binding capability is not copyable")
        def __deepcopy__(self, memo): raise TypeError("L2 binding capability is not copyable")
        def __reduce_ex__(self, protocol): raise TypeError("L2 binding capability is not serializable")
        def _bind(self, config, token):
            if token is not issuer or self._config_ref is not None: raise ValueError("L2 binding capability cannot be reissued")
            import weakref
            context, execution, loaded = self._composition.context, self._composition.context.execution_identity, self._composition.loaded_strategy
            self._snapshot = (config.registry, context, context.bundle, loaded, execution, loaded.strategies, tuple(loaded.strategies.items()), tuple(item.macro_entry_gate_enabled for item in loaded.strategies.values()), self._composition.actor_plan, tuple(self._composition.actor_plan.actors), self._actors, config.backtest_config, config.strategies_dir, config.strategy_name, config.execution_mode, config.l2_instrument_id, config.l2_venue, execution["sizing"], execution["bracket"], execution["maker_fee"], execution["taker_fee"], execution["base_latency_ms"], execution["insert_latency_ms"], execution["cancel_latency_ms"])
            self._config_ref = weakref.ref(config)
        def bound_config(self): return self._config_ref() if self._config_ref else None
        def validate_config(self, config):
            if self.bound_config() is not config or self._snapshot is None: raise ValueError("validated L2 binding identity is invalid")
            (registry, context, bundle, loaded, execution, mapping, mapping_items, macros, plan, plan_actors, actors, backtest, directory, name, mode, instrument, venue, sizing, bracket, maker, taker, base, insert, cancel) = self._snapshot
            required = {"registry", "backtest_config", "preloaded_strategies", "l2_execution_identity", "l2_actor_instances", "l2_instrument_id", "l2_venue", "l2_binding_capability"}
            if (not required <= vars(config).keys() or config.l2_binding_capability is not self or config.registry is not registry or config.backtest_config is not backtest or config.preloaded_strategies is not mapping or config.l2_execution_identity is not execution or config.l2_actor_instances is not actors or (config.strategies_dir, config.strategy_name, config.execution_mode, config.l2_instrument_id, config.l2_venue) != (directory, name, mode, instrument, venue) or self._composition.context is not context or context.bundle is not bundle or self._composition.loaded_strategy is not loaded or context.loaded_strategy is not loaded or bundle.loaded_strategy is not loaded or context.execution_identity is not execution or tuple(loaded.strategies.items()) != mapping_items or tuple(item.macro_entry_gate_enabled for item in loaded.strategies.values()) != macros or self._composition.actor_plan is not plan or tuple(plan.actors) != plan_actors or tuple(_canonical_actor_name(actor) for actor in actors) != ("OHLCVActor", "TechnicalIndicatorsActor") or any(getattr(actor, "_registry", None) is not registry for actor in actors) or backtest.execution_mode != mode or (backtest.maker_fee, backtest.taker_fee) != (maker, taker) or (backtest.sizing_mode_override, backtest.fixed_usd_amount_override) != (sizing["mode"], sizing["value"]) or execution["sizing"] is not sizing or execution["bracket"] is not bracket or (execution["base_latency_ms"], execution["insert_latency_ms"], execution["cancel_latency_ms"]) != (base, insert, cancel)): raise ValueError("validated L2 binding was mutated")
            return self._composition, actors

    if not isinstance(composition, BoundL2Composition):
        raise ValueError("bound L2 composition is invalid")
    context = composition.context
    if (
        composition._provenance is not _BOUND_L2_COMPOSITION_PROVENANCE
        or composition.loaded_strategy is not context.loaded_strategy
        or context.loaded_strategy is not context.bundle.loaded_strategy
        or context.execution_identity is not context.bundle.execution
    ):
        raise ValueError("bound L2 authority identity is invalid")
    expected = ("OHLCVActor", "TechnicalIndicatorsActor")
    actor_tuple = tuple(actors)
    if (
        tuple(composition.actor_plan.actors) != expected
        or len(actor_tuple) != 2
        or not _is_selected_ohlcv_actor(actor_tuple[0])
        or not _is_selected_technical_actor(actor_tuple[1])
        or any(getattr(actor, "_registry", None) is not registry for actor in actor_tuple)
    ):
        raise ValueError("bound L2 actor order or registry is invalid")
    execution = context.execution_identity
    sizing = execution["sizing"]
    capability = Capability(composition, actor_tuple, issuer)
    config = YAMLSignalStrategyConfig(
        strategies_dir=str(context.bundle.strategy.path.parent), registry=registry,
        backtest_config=BacktestConfig(
            strategy_file=str(context.bundle.strategy.path), strategy_name=context.loaded_strategy.file_stem,
            execution_mode="nautilus_l2_fill", maker_fee=execution["maker_fee"],
            taker_fee=execution["taker_fee"], sizing_mode_override=sizing["mode"],
            fixed_usd_amount_override=sizing["value"],
        ),
        strategy_name=context.loaded_strategy.file_stem, execution_mode="nautilus_l2_fill",
        preloaded_strategies=context.loaded_strategy.strategies,
        l2_execution_identity=execution, l2_actor_instances=actor_tuple,
        l2_instrument_id=execution["instrument_id"], l2_venue="BINANCE", l2_binding_capability=capability,
    )
    capability._bind(config, issuer)
    return YAMLSignalStrategy(config)


def _assert_canonical_actor_set(actor_names: list[str], *, context: str) -> None:
    """Guard against drift between an engine_runner build path and
    actor_planner.FULL_ACTOR_ORDER (the single source of truth for the
    canonical 27-actor plan).

    Compares as a SET (not order) — build_registry_and_actors and
    build_raw_actors_and_strategy construct actors in slightly different
    sequences for wiring reasons, but the resulting canonical actor set must
    always be identical to FULL_ACTOR_ORDER.

    Excludes additive/gated depth actors (DepthSnapshotActor, WallActor,
    StackingActor, ...) by design — callers must NOT include those in
    `actor_names`. Depth actors are appended separately (design D2/D6) and
    are intentionally NOT part of FULL_ACTOR_ORDER.
    """
    canonical = set(FULL_ACTOR_ORDER)
    got = set(actor_names)
    if got != canonical:
        missing = sorted(canonical - got)
        extra = sorted(got - canonical)
        raise AssertionError(
            f"{context}: constructed actor set diverges from "
            f"actor_planner.FULL_ACTOR_ORDER ({len(FULL_ACTOR_ORDER)} actors). "
            f"missing={missing} extra={extra}"
        )


# L1 follow-up (jd-followups-hygiene): per-actor expected routing map.
#
# _assert_canonical_actor_set only checks the UNION of actors_with_bar and
# actors_tick against FULL_ACTOR_ORDER. That is blind to an actor that is
# dual-registered in BOTH lists (e.g. CVDActor, needed for both bar-close and
# tick-driven publication) being silently dropped from ONLY ONE of them — the
# name still survives via the other list, so the union-based set-equality
# check keeps passing while the dropped routing (e.g. bar-close publication)
# is silently dead.
#
# This map records, for each canonical actor, which of actors_with_bar /
# actors_tick it is REQUIRED to appear in:
#   "both"      — dual-registered (most indicator actors: need bar-close AND
#                  tick-driven behavior).
#   "bar_only"  — bar-based only, no on_trade_tick handler
#                 (TechnicalIndicatorsActor).
#   "tick_only" — tick-driven only, no on_bar handler in this wiring
#                 (OITrackerActor, TradeVelocityActor).
#   "none"      — neither list; consumes data via the message bus instead
#                 (FlowEmaActor, FR-CF-1).
_ROUTING_BOTH = "both"
_ROUTING_BAR_ONLY = "bar_only"
_ROUTING_TICK_ONLY = "tick_only"
_ROUTING_NONE = "none"

_EXPECTED_ACTOR_ROUTING: dict[str, str] = {
    "VWAPActor": _ROUTING_BOTH,
    "OHLCVActor": _ROUTING_BOTH,
    "BarStatsActor": _ROUTING_BOTH,
    "GeneralAccumulatorsActor": _ROUTING_BOTH,
    "OITrackerActor": _ROUTING_TICK_ONLY,
    "VolumeProfileActor": _ROUTING_BOTH,
    "VwapMultiperiodActor": _ROUTING_BOTH,
    "PriceLevelsActor": _ROUTING_BOTH,
    "FundingActor": _ROUTING_BOTH,
    "NetPositionsActor": _ROUTING_BOTH,
    "CVDActor": _ROUTING_BOTH,
    "DeltaActor": _ROUTING_BOTH,
    "ChangepointActor": _ROUTING_BAR_ONLY,
    "FlowEmaActor": _ROUTING_NONE,
    "AggressiveOrderTrackerActor": _ROUTING_BOTH,
    "AbsorptionActor": _ROUTING_BOTH,
    "ImbalanceActor": _ROUTING_BOTH,
    "TrappedActor": _ROUTING_BOTH,
    "SweepActor": _ROUTING_BOTH,
    "FootprintActor": _ROUTING_BOTH,
    "AggTradeOrderFlowExtrasActor": _ROUTING_BOTH,
    "TradeVelocityActor": _ROUTING_TICK_ONLY,
    "LevelRejectionActor": _ROUTING_BOTH,
    "FlowConfluenceActor": _ROUTING_BAR_ONLY,
    "OISignalsActor": _ROUTING_BOTH,
    "LiquidationActor": _ROUTING_BOTH,
    "TechnicalIndicatorsActor": _ROUTING_BAR_ONLY,
}


def _assert_routing_map_completeness(
    routing_map: dict[str, str], expected_names: tuple[str, ...] | list[str], *, context: str
) -> None:
    """F1 follow-up (jd-followups-hygiene 4R round): guard against
    `_EXPECTED_ACTOR_ROUTING` silently drifting out of sync with
    `FULL_ACTOR_ORDER`.

    `_assert_actor_routing` only iterates `routing_map.items()` — a future
    26th actor added to `FULL_ACTOR_ORDER` (and to the actual bar/tick
    routing lists in `build_registry_and_actors`) but FORGOTTEN in
    `_EXPECTED_ACTOR_ROUTING` would never be routing-checked at all, since
    the per-actor loop has no entry to check it against. This re-opens the
    exact class of blind spot L1 was written to close, just one level up
    (map completeness rather than per-actor routing). Also flags a stale
    entry left in the map for an actor no longer in FULL_ACTOR_ORDER, so the
    map can't silently rot in the other direction either.
    """
    canonical = set(expected_names)
    got = set(routing_map)
    if got != canonical:
        missing = sorted(canonical - got)
        extra = sorted(got - canonical)
        raise RuntimeError(
            f"{context}: _EXPECTED_ACTOR_ROUTING diverges from "
            f"actor_planner.FULL_ACTOR_ORDER ({len(canonical)} actors). "
            f"missing={missing} extra={extra}"
        )


def _assert_actor_routing(
    actors_with_bar_names: set[str], actors_tick_names: set[str], *, context: str
) -> None:
    """Per-actor routing guard — closes the L1 blind spot in
    _assert_canonical_actor_set (set-level union check cannot detect an
    actor dropped from only ONE of actors_with_bar/actors_tick while it
    remains in the other, or in neither).

    Only applies to `build_registry_and_actors`, the one build path with a
    real bar/tick list split (`build_raw_actors_and_strategy` constructs a
    single flat factory list — no per-list routing to check there).

    Runs `_assert_routing_map_completeness` first (F1 follow-up) on every
    call, so this guard's own source-of-truth map is checked for drift vs
    FULL_ACTOR_ORDER at every build, not just at import time.
    """
    _assert_routing_map_completeness(_EXPECTED_ACTOR_ROUTING, FULL_ACTOR_ORDER, context=context)

    mismatches: list[str] = []
    for name, expected in _EXPECTED_ACTOR_ROUTING.items():
        in_bar = name in actors_with_bar_names
        in_tick = name in actors_tick_names
        ok = (
            (expected == _ROUTING_BOTH and in_bar and in_tick)
            or (expected == _ROUTING_BAR_ONLY and in_bar and not in_tick)
            or (expected == _ROUTING_TICK_ONLY and in_tick and not in_bar)
            or (expected == _ROUTING_NONE and not in_bar and not in_tick)
        )
        if not ok:
            mismatches.append(
                f"{name}: expected routing='{expected}', got bar={in_bar} tick={in_tick}"
            )
    if mismatches:
        raise RuntimeError(
            f"{context}: actor routing diverged from expected per-actor "
            f"bar/tick routing (_EXPECTED_ACTOR_ROUTING). " + "; ".join(mismatches)
        )


def _assert_raw_factory_order(
    factory_names: list[str], *, expected: list[str], context: str
) -> None:
    """L2 follow-up (jd-followups-hygiene): explicit-raise replacement for the
    former bare `assert _factory_names == list(_RAW_ACTOR_FACTORY_NAMES)` in
    build_raw_actors_and_strategy. A bare `assert` is stripped by `python -O`
    (unlike `_assert_canonical_actor_set`, which already used an explicit
    `raise`), so this check must raise explicitly to survive `-O` too.
    """
    if factory_names != expected:
        raise RuntimeError(
            f"{context}: actor_factories order diverged from "
            f"_RAW_ACTOR_FACTORY_NAMES. factories={factory_names} "
            f"expected={expected}"
        )


def _resolve_imbalance_warmup_trades(
    *,
    data_dir: Path,
    replay_start_ms: int,
    symbol: str,
    enabled: bool,
    lookback_days: int,
    explicit_trades: Any = None,
) -> Any:
    """Resolve optional Imbalance aggTrades warmup rows for actor construction."""
    if explicit_trades is not None:
        return explicit_trades
    if not enabled:
        return None
    if lookback_days <= 0:
        raise ValueError("imbalance_warmup_lookback_days must be > 0 when warmup is enabled")

    from backend_nautilus.backtest.data_loader import DataLoader

    df = DataLoader(data_dir=str(data_dir)).load_agg_trades_before(
        replay_start_ms=replay_start_ms,
        lookback_days=lookback_days,
        symbol=symbol,
    )
    return df.to_dict("records")


def _experimental_minimal_plan_enabled() -> bool:
    """Return True only when experimental strategy-specific actor plans are allowed."""
    return os.environ.get("RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN", "").lower() in {
        "1", "true", "yes", "on",
    }


def _is_vah_minimal_candidate(condition_indicators: set[str]) -> bool:
    """Detect the narrow VAH diagnostic candidate set.

    This is intentionally not enough to enable the minimal plan. The caller must
    also opt in through RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN because the
    canonical path must use full/generic actors unless parity gates prove a
    dependency-aware plan is safe.
    """
    return bool(condition_indicators) and condition_indicators.issubset({
        "vah_1D_position",
        "trades_15m_vol_divergence",
    })


class MinimalOHLCVActor(Actor):
    """Tick-driven OHLCV keys consumed by YAMLSignalStrategy for VAH plan.

    Mirrors OHLCVActor's boundary behavior for the keys the strategy consumes,
    without calculating/publishing all timeframes and registry keys per tick.
    """

    def __init__(self, registry: Any, instrument_id: Any) -> None:
        Actor.__init__(self)
        self._registry = registry
        self._instrument_id = instrument_id
        self._period_start_5m: int = 0
        self._period_start_4h: int = 0
        self._open_5m = 0.0
        self._high_5m = 0.0
        self._low_5m = float("inf")
        self._close_5m = 0.0
        self._close_4h = 0.0

    def on_start(self) -> None:
        self.subscribe_trade_ticks(self._instrument_id)

    def on_trade_tick(self, tick: Any) -> None:
        ts_ms = tick.ts_event // 1_000_000
        price = float(tick.price)
        ps_5m = (ts_ms // 1000 // 300) * 300 * 1000
        ps_4h = (ts_ms // 1000 // 14_400) * 14_400 * 1000

        if self._period_start_5m == 0:
            self._period_start_5m = ps_5m
        elif ps_5m > self._period_start_5m:
            if self._close_5m > 0:
                self._registry.set("ohlcv_close", self._close_5m)
            self._period_start_5m = ps_5m
            self._open_5m = 0.0
            self._high_5m = 0.0
            self._low_5m = float("inf")
            self._close_5m = 0.0

        if self._open_5m == 0:
            self._open_5m = price
        if price > self._high_5m:
            self._high_5m = price
        if price < self._low_5m:
            self._low_5m = price
        self._close_5m = price
        self._registry.set("ohlcv_5m_high", self._high_5m)
        self._registry.set("ohlcv_5m_low", self._low_5m)
        self._registry.set("ohlcv_5m_close", self._close_5m)

        if self._period_start_4h == 0:
            self._period_start_4h = ps_4h
        elif ps_4h > self._period_start_4h:
            self._period_start_4h = ps_4h
            self._close_4h = 0.0
        self._close_4h = price
        self._registry.set("ohlcv_4h_close", self._close_4h)

    def on_bar(self, bar: Any) -> None:
        pass


class MinimalBarStats4hActor(Actor):
    """Tick-driven 4h-only BarStats history for MarketModeClassifier.

    Market mode uses only high/low/close from recent 4h bars. We update those
    from the same TradeTick stream as the full BarStatsActor, but avoid all
    unused lower timeframes and registry keys.
    """

    def __init__(self, registry: Any, instrument_id: Any) -> None:
        Actor.__init__(self)
        self._registry = registry
        self._instrument_id = instrument_id
        self._history: list[dict] = []
        self._period_start_ms: int = 0
        self._open = 0.0
        self._high = 0.0
        self._low = float("inf")
        self._close = 0.0

    def on_start(self) -> None:
        self.subscribe_trade_ticks(self._instrument_id)

    def _close_current(self) -> None:
        if self._period_start_ms <= 0 or self._open <= 0:
            return
        self._history.append({
            "high": self._high,
            "low": self._low if self._low != float("inf") else 0.0,
            "close": self._close,
            "period_start_ms": self._period_start_ms,
        })
        self._registry.set("bar_stats_4h_history", self._history[-10:])

    def on_trade_tick(self, tick: Any) -> None:
        ts_ms = tick.ts_event // 1_000_000
        ps = (ts_ms // 1000 // 14_400) * 14_400 * 1000
        price = float(tick.price)

        if self._period_start_ms == 0:
            self._period_start_ms = ps
        elif ps > self._period_start_ms:
            self._close_current()
            self._period_start_ms = ps
            self._open = 0.0
            self._high = 0.0
            self._low = float("inf")
            self._close = 0.0

        if self._open == 0:
            self._open = price
        if price > self._high:
            self._high = price
        if price < self._low:
            self._low = price
        self._close = price

    def on_bar(self, bar: Any) -> None:
        pass


class MinimalCVD4hActor(Actor):
    """Publish only `cvd_divergence_4h` for MarketModeClassifier."""

    def __init__(self, registry: Any, instrument_id: Any, data_dir: Path, replay_start_ms: int) -> None:
        Actor.__init__(self)
        from backend_nautilus.indicators.orderflow.cvd import CVDCalculator

        self._registry = registry
        self._instrument_id = instrument_id
        self._data_dir = data_dir
        self._replay_start_ms = replay_start_ms
        self._cvd_calc = CVDCalculator()
        self._current_price = 0.0

    def on_start(self) -> None:
        from nautilus_trader.model.data import BarSpecification, BarType
        from nautilus_trader.model.enums import BarAggregation, PriceType
        from backend_nautilus.data.klines import aggregate_klines

        self.subscribe_trade_ticks(self._instrument_id)
        self.subscribe_bars(BarType(self._instrument_id, BarSpecification(4, BarAggregation.HOUR, PriceType.LAST)))
        for k in aggregate_klines(self._data_dir, self._replay_start_ms, 14_400_000, max_bars=42):
            self._cvd_calc.seed_from_klines("4h", [{
                "taker_buy_base_vol": k.get("taker_buy_volume", 0.0),
                "volume": k.get("volume", 0.0),
                "close": k.get("close", 0.0),
                "timestamp": k.get("timestamp", 0.0),
            }])

    def on_trade_tick(self, tick: Any) -> None:
        from nautilus_trader.model.enums import AggressorSide

        qty = float(tick.size)
        delta = -qty if tick.aggressor_side == AggressorSide.SELLER else qty
        self._current_price = float(tick.price)
        self._cvd_calc._current_price = self._current_price
        self._cvd_calc._cvd["4h"] += delta

    def on_bar(self, bar: Any) -> None:
        from backend_nautilus.indicators.base_accumulator_actor import _bar_type_to_tf

        if _bar_type_to_tf(bar.bar_type) != "4h":
            return
        period_start_ms = (bar.ts_event // 1_000_000) - 14_400_000
        self._cvd_calc.close_period("4h", period_start_ms / 1000.0)
        div = self._cvd_calc.check_divergence("4h")
        self._registry.set("cvd_divergence_4h", div["divergence"])

# ── Timeframe constants ────────────────────────────────────────────────────────

_TF_MS: Dict[str, int] = {
    "5m":  300_000,
    "15m": 900_000,
    "1h":  3_600_000,
    "4h":  14_400_000,
    "1D":  86_400_000,
}
_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")
_AGG_TFS = ("5m", "15m", "1h")   # Actors that only support 5m/15m/1h (snapshot-based)


# ── Result container ───────────────────────────────────────────────────────────

@dataclass
class NautilusRunResult:
    """Output of run_replay_loop().

    trade_history: list of SimulatedTrade dicts (from strat._sim.trade_history)
    signals:       list of Signal objects (from strat.signals)
    final_capital: float — final equity after replay
    equity_curve:  list of equity curve dicts (from strat._sim.equity_curve)
    """
    trade_history: List[Dict[str, Any]] = field(default_factory=list)
    signals: List[Any] = field(default_factory=list)
    final_capital: float = 0.0
    equity_curve: List[Dict[str, Any]] = field(default_factory=list)


def _result_from_strategy(strategy: Any, initial_capital: float = 0.0) -> NautilusRunResult:
    """Build a run result from compat simulator or native event ledger state."""
    sim = getattr(strategy, "_sim", None)
    if sim is not None:
        return NautilusRunResult(
            trade_history=[t.to_dict() for t in sim.trade_history],
            signals=strategy.signals,
            final_capital=sim.capital,
            equity_curve=sim.equity_curve,
        )

    trade_history = list(getattr(strategy, "native_trade_history", []))
    ledger = getattr(strategy, "_native_ledger", None)
    equity_curve = list(getattr(ledger, "equity_snapshots", [])) if ledger is not None else []
    final_capital = equity_curve[-1]["equity"] if equity_curve else initial_capital
    return NautilusRunResult(
        trade_history=trade_history,
        signals=getattr(strategy, "signals", []),
        final_capital=final_capital,
        equity_curve=equity_curve,
    )


@dataclass
class ReplayState:
    """State carried across streamed replay chunks.

    Keeps period-boundary routing continuous across multiple daily parquet files,
    avoiding per-day actor reinitialization while preserving one event timeline.
    """
    last_price: dict
    boundary: PeriodBoundaryTracker
    initialized: bool = False
    trade_offset: int = 0


# ── Period boundary tracker ────────────────────────────────────────────────────

class PeriodBoundaryTracker:
    """Tracks 5/15/60/240/1440-min period boundaries and emits bar close calls.

    This is the CANONICAL implementation — `_ab_capture_new.py` and
    `test_trade_parity.py` import THIS class directly (do not re-inline a
    local copy in either file). If you ever see a local `PeriodBoundaryTracker`
    class reappear in a test/oracle file, it has drifted from this one and
    is almost certainly STALE (e.g. emitting synthetic flat bars instead of
    real OHLCV) — replace it with an import from here, do NOT copy this
    class's logic back INTO it.
    """

    def __init__(self, actors_with_bar: list, instrument_id: Any, last_price_ref: dict):
        self._actors = actors_with_bar
        self._instrument_id = instrument_id
        self._last_price = last_price_ref
        self._period_start: Dict[str, int] = {}
        # Per-TF running OHLCV accumulator for the CURRENTLY OPEN period.
        # Keys: open (first trade price), high (max), low (min),
        # close (last trade price), volume (sum of qty). None until the
        # first trade of a period arrives.
        self._accum: Dict[str, Optional[Dict[str, float]]] = {}
        # Snapshot of the accumulator for the JUST-CLOSED period, populated
        # by feed() on boundary crossing and consumed by emit_bars() — this
        # is what makes emit_bars real instead of a synthetic flat bar.
        self._closed_accum: Dict[str, list[tuple[int, Dict[str, float]]]] = {}
        # Set True by flush_open_bars() once the terminal bar has been
        # emitted. `flush_open_bars()` is meant to run exactly once, at
        # true end-of-replay — a trade fed AFTER that point would be
        # accumulating into an accumulator that has already been nulled
        # out and reported as closed, which is a caller misuse (e.g. a
        # hypothetical future chunked-streaming caller that calls
        # `run_replay_loop(..., finalize=True)` per chunk instead of only
        # on the final chunk). `feed()` raises if this is set.
        self._flushed: bool = False

    def initialize(self, ts_ms: int) -> None:
        for tf, dur_ms in _TF_MS.items():
            self._period_start[tf] = (ts_ms // dur_ms) * dur_ms
            self._accum[tf] = None

    def feed(self, ts_ms: int, price: float, qty: float) -> List[str]:
        """Update per-TF OHLCV accumulators with this trade and return the
        list of TFs whose period just closed (boundary crossed by this
        trade's timestamp).

        Queue each closed period, including flat zero-volume gap bars.
        The current trade seeds its start-inclusive bucket after those bars;
        flush_open_bars() emits the terminal partial period.
        """
        if self._flushed:
            raise RuntimeError(
                "PeriodBoundaryTracker.feed() called after flush_open_bars() — "
                "the terminal bar for this replay has already been emitted and "
                "the open-period accumulators nulled out. This is a caller "
                "misuse (e.g. streaming more trades into a tracker that was "
                "already finalized) — flush_open_bars() must only be called "
                "once, after the very last trade of the whole replay."
            )

        closed: List[str] = []
        for tf in _ALL_TFS:
            dur_ms = _TF_MS[tf]
            new_period = (ts_ms // dur_ms) * dur_ms
            acc = self._accum.get(tf)

            if new_period > self._period_start[tf]:
                # Boundary crossed: snapshot the closed period's OHLCV, then
                # reset + seed the new period's accumulator with this trade.
                closed.append(tf)
                old_start = self._period_start[tf]
                self._period_start[tf] = new_period
                if acc is not None:
                    queue = [(old_start + dur_ms, acc)]
                    for end in range(old_start + 2 * dur_ms, new_period + 1, dur_ms):
                        close = acc["close"]
                        queue.append((end, {"open": close, "high": close, "low": close, "close": close, "volume": 0.0}))
                    self._closed_accum[tf] = queue
                self._accum[tf] = {
                    "open": price, "high": price, "low": price,
                    "close": price, "volume": qty,
                }
            elif acc is None:
                # First trade of this (already current) period.
                self._accum[tf] = {
                    "open": price, "high": price, "low": price,
                    "close": price, "volume": qty,
                }
            else:
                if acc["volume"] == 0:
                    acc.update(open=price, high=price, low=price, close=price, volume=qty)
                else:
                    if price > acc["high"]:
                        acc["high"] = price
                    if price < acc["low"]:
                        acc["low"] = price
                    acc["close"] = price
                    acc["volume"] += qty
        return closed

    def advance_window(self, window_end_ms: int) -> None:
        """Dispatch completed periods through the window end without finalizing."""
        if self._flushed:
            raise RuntimeError("cannot advance a finalized tracker")
        closed = []
        for tf in _ALL_TFS:
            acc = self._accum.get(tf)
            if acc is None:
                continue
            duration = _TF_MS[tf]
            end = self._period_start[tf] + duration
            queue = []
            while end <= window_end_ms:
                queue.append((end, acc))
                price = acc["close"]
                acc = {"open": price, "high": price, "low": price, "close": price, "volume": 0.0}
                self._period_start[tf] = end
                end += duration
            if queue:
                self._accum[tf] = acc
                self._closed_accum[tf] = queue
                closed.append(tf)
        if closed:
            self.emit_bars(closed, window_end_ms)

    def emit_bars(self, closed_tfs: List[str], ts_ms: int) -> None:
        from nautilus_trader.model.data import Bar, BarSpecification, BarType
        from nautilus_trader.model.enums import BarAggregation, PriceType
        from nautilus_trader.model.objects import Price, Quantity

        _spec_map = {
            "5m":  (5,  BarAggregation.MINUTE),
            "15m": (15, BarAggregation.MINUTE),
            "1h":  (1,  BarAggregation.HOUR),
            "4h":  (4,  BarAggregation.HOUR),
            "1D":  (1,  BarAggregation.DAY),
        }
        pending = []
        for tf in closed_tfs:
            queue = self._closed_accum.pop(tf, None)
            if not queue:
                raise RuntimeError(f"emit_bars(tf={tf!r}) called with no closed accumulator")
            pending.extend((end, _ALL_TFS.index(tf), tf, acc) for end, acc in queue)
        for end, _, tf, acc in sorted(pending):
            bar_ts_ns = end * 1_000_000
            step, agg = _spec_map[tf]
            spec = BarSpecification(step, agg, PriceType.LAST)
            bar_type = BarType(self._instrument_id, spec)
            o, h, l, c, v = acc["open"], acc["high"], acc["low"], acc["close"], acc["volume"]

            bar = Bar(
                bar_type=bar_type,
                open=Price.from_str(f"{o:.2f}"),
                high=Price.from_str(f"{h:.2f}"),
                low=Price.from_str(f"{l:.2f}"),
                close=Price.from_str(f"{c:.2f}"),
                volume=Quantity.from_str(f"{v:.8f}"),
                ts_event=bar_ts_ns,
                ts_init=bar_ts_ns,
            )
            self._dispatch_bar(bar, tf)

    def _dispatch_bar(self, bar: Any, tf: str) -> None:
        """Fan `bar` out to every wired actor's `on_bar`, FAIL-LOUD.

        Previously a raising actor was swallowed here (`except Exception:
        logger.debug(...)`) — the run would "succeed" while that actor's
        bar-driven indicators (VWAP, VwapMultiperiod, etc.) silently froze
        for the rest of the replay. All actors still get a chance to run
        (so one broken actor doesn't hide errors in the others), but any
        failure(s) are collected and re-raised after the loop with the
        offending actor class + TF attached, so a broken actor aborts the
        run instead of producing corrupted-looking-clean output.
        """
        errors: List[tuple] = []
        for actor in self._actors:
            try:
                actor.on_bar(bar)
            except Exception as exc:
                errors.append((actor.__class__.__name__, exc))
        if errors:
            details = "; ".join(f"{name}: {exc!r}" for name, exc in errors)
            raise RuntimeError(
                f"on_bar(tf={tf}) failed for {len(errors)} actor(s): {details}"
            ) from errors[0][1]

    def flush_open_bars(self) -> None:
        """Emit a terminal bar for every TF with a still-open (never
        boundary-closed) period accumulator — call exactly ONCE, after the
        last trade of the (whole) replay has been fed.

        `feed()` only closes/emits a period when a SUBSEQUENT trade crosses
        its boundary. At end-of-replay the final in-progress period has no
        subsequent trade to trigger that close, so without this method
        compat would silently drop it — one bar short of what
        `bars_from_df`'s offline groupby produces for the same data (it
        DOES materialize a trailing partial period as long as at least one
        trade fell inside it).

        Unlike `emit_bars()` (which is only ever invoked with
        `self._period_start[tf]` ALREADY advanced past the just-closed
        period by `feed()`), the still-open period here was NEVER closed by
        a boundary crossing — `self._period_start[tf]` still holds the
        OPEN period's OWN start. The correct ts_event for this terminal bar
        is therefore `open_period_start + dur_ms` (matching
        `bars_from_df`'s `period_start + dur_ms` convention), NOT
        `self._period_start[tf]` taken as-is the way `emit_bars()` does.

        Iterates TFs in the fixed `_ALL_TFS` order for determinism; empty
        intermediate periods are emitted during boundary crossing.
        """
        from nautilus_trader.model.data import Bar, BarSpecification, BarType
        from nautilus_trader.model.enums import BarAggregation, PriceType
        from nautilus_trader.model.objects import Price, Quantity

        _spec_map = {
            "5m":  (5,  BarAggregation.MINUTE),
            "15m": (15, BarAggregation.MINUTE),
            "1h":  (1,  BarAggregation.HOUR),
            "4h":  (4,  BarAggregation.HOUR),
            "1D":  (1,  BarAggregation.DAY),
        }

        for tf in _ALL_TFS:
            acc = self._accum.get(tf)
            if acc is None:
                continue  # no trades in this TF's open period — nothing to flush

            dur_ms = _TF_MS[tf]
            open_period_start = self._period_start[tf]
            bar_ts_ns = (open_period_start + dur_ms) * 1_000_000

            step, agg = _spec_map[tf]
            spec = BarSpecification(step, agg, PriceType.LAST)
            bar_type = BarType(self._instrument_id, spec)

            o, h, l, c, v = acc["open"], acc["high"], acc["low"], acc["close"], acc["volume"]
            bar = Bar(
                bar_type=bar_type,
                open=Price.from_str(f"{o:.2f}"),
                high=Price.from_str(f"{h:.2f}"),
                low=Price.from_str(f"{l:.2f}"),
                close=Price.from_str(f"{c:.2f}"),
                volume=Quantity.from_str(f"{v:.8f}"),
                ts_event=bar_ts_ns,
                ts_init=bar_ts_ns,
            )
            self._dispatch_bar(bar, tf)

            # Consumed — guards against a defensive double-call re-emitting
            # the same terminal bar (this method is meant to run once, at
            # true end-of-replay).
            self._accum[tf] = None

        # Mark finalized — any subsequent feed() is a caller misuse (see
        # feed()'s guard and this class's `_flushed` docstring).
        self._flushed = True


# ── Kernel stub factory ────────────────────────────────────────────────────────

def _make_kernel_stubs(trader_id: str = "RUNNER-001"):
    """Create shared (clock, msgbus, cache, portfolio) set for register_base."""
    from nautilus_trader.common.component import TestClock, MessageBus
    from nautilus_trader.model.identifiers import TraderId
    from nautilus_trader.test_kit.stubs.component import TestComponentStubs

    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    return clock, msgbus, cache, portfolio


# ── Actor wiring ───────────────────────────────────────────────────────────────

def build_registry_and_actors(
    data_dir: Path,
    replay_start_ms: int,
    instrument_id: Any,
    trader_id: str = "RUNNER-001",
    verbose: bool = False,
    imbalance_warmup_trades: Any = None,
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
    symbol: str = "btcusdt",
) -> tuple:
    """Instantiate, register, and seed all 26 Actors.

    Returns:
        (registry, actors_with_bar, actors_tick)

        actors_with_bar: ordered list for bar-close routing (indicator Actors first).
                         Includes TechnicalIndicatorsActor (Módulo 3.3, Actor #20).
                         Includes LiquidationActor (Módulo 3.1, Actor #19).
        actors_tick:     ordered list for on_trade_tick routing (includes strategy slot
                         — filled by build_strategy() after calling this).
    """
    # Suppress noise unless verbose
    if not verbose:
        logging.getLogger("backend_nautilus.indicators.orderflow.footprint").setLevel(logging.CRITICAL)
        logging.getLogger("backend_nautilus.indicators").setLevel(logging.CRITICAL)
        logging.getLogger("signals").setLevel(logging.CRITICAL)

    # ── Core imports ──────────────────────────────────────────────────────────
    from backend_nautilus.registry.adapter import RegistryAdapter

    # General Actors
    from backend_nautilus.indicators.general.vwap_actor import (
        VWAPActor, VWAP_PUBLISH_THROTTLE_MS, _make_bar_type_1d,
    )
    from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
    from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor
    from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
    from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
    from backend_nautilus.indicators.general.volume_profile_actor import VolumeProfileActor
    from backend_nautilus.indicators.general.vwap_multiperiod_actor import VwapMultiperiodActor
    from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsActor
    from backend_nautilus.indicators.general.funding_actor import FundingActor
    from backend_nautilus.indicators.general.net_positions_actor import NetPositionsActor

    # Technical Indicators Actor (Módulo 3.3)
    from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor

    # OrderFlow Actors
    from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
    from backend_nautilus.indicators.orderflow.changepoint_actor import ChangepointActor
    from backend_nautilus.indicators.orderflow.flow_ema_actor import FlowEmaActor
    from backend_nautilus.indicators.orderflow.aggressive_actor import (
        AggressiveOrderTrackerActor, _make_bar_type_agg as _agg_bar,
    )
    from backend_nautilus.indicators.orderflow.absorption_actor import (
        AbsorptionActor, _make_bar_type_agg as _abs_bar,
    )
    from backend_nautilus.indicators.orderflow.imbalance_actor import (
        ImbalanceActor, _make_bar_type_agg as _imb_bar,
    )
    from backend_nautilus.indicators.orderflow.trapped_actor import (
        TrappedActor, _make_bar_type_agg as _trap_bar,
    )
    from backend_nautilus.indicators.orderflow.sweep_actor import (
        SweepActor, _make_bar_type_agg as _sweep_bar,
    )
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    from backend_nautilus.indicators.orderflow.flow_confluence_actor import FlowConfluenceActor
    from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
    from backend_nautilus.indicators.orderflow.footprint_actor import (
        FootprintActor, _make_bar_type_agg as _fp_bar,
    )
    from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import AggTradeOrderFlowExtrasActor
    from backend_nautilus.indicators.orderflow.trade_velocity_actor import TradeVelocityActor
    from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor

    clock, msgbus, cache, portfolio = _make_kernel_stubs(trader_id)

    def reg(actor):
        actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
        return actor

    registry = RegistryAdapter()
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    shared_engine = None
    if native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import load_native, NATIVE_ENGINE_SHA256
        shared_engine = load_native(NATIVE_ENGINE_SHA256).IndicatorEngine()

    # ── 1. VWAPActor ──────────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding VWAPActor...", flush=True)
    vwap_actor = reg(_make_vwap_actor(registry, data_dir, replay_start_ms, engine=shared_engine))
    vwap_actor._seed_from_klines()
    vwap_actor._last_publish_ts_ms = -VWAP_PUBLISH_THROTTLE_MS
    vwap_actor._bar_type_1d = _make_bar_type_1d(instrument_id)

    # ── 2. OHLCVActor ─────────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding OHLCVActor...", flush=True)
    ohlcv_actor = reg(_make_ohlcv_actor(registry, data_dir, engine=shared_engine))
    ohlcv_actor._setup_bar_types()
    for tf in _ALL_TFS:
        ohlcv_actor._is_warmed_up[tf] = True

    # ── 3. BarStatsActor ──────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding BarStatsActor...", flush=True)
    bar_stats_actor = reg(_make_bar_stats_actor(registry, data_dir, engine=shared_engine))
    bar_stats_actor._setup_bar_types()
    bar_stats_actor._seed_all()

    # ── 4. GeneralAccumulatorsActor ───────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding GeneralAccumulatorsActor...", flush=True)
    gen_accum_actor = reg(_make_general_accumulators_actor(registry, data_dir, replay_start_ms, engine=shared_engine))
    gen_accum_actor._setup_bar_types()
    gen_accum_actor._seed_all(replay_start_ms)

    # ── 5. OITrackerActor ─────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding OITrackerActor...", flush=True)
    oi_tracker_actor = reg(_make_oi_tracker_actor(registry, data_dir, replay_start_ms, engine=shared_engine))
    oi_tracker_actor._seed_from_oi_lookup()

    # ── 6. VolumeProfileActor ─────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding VolumeProfileActor...", flush=True)
    vol_profile_actor = reg(_make_volume_profile_actor(
        registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms, engine=shared_engine,
    ))
    try:
        vol_profile_actor._seed()
    except Exception as exc:
        logger.debug("VolumeProfileActor seed warn: %s", exc)
    vol_profile_actor._last_publish_ts_ms = 0

    # ── 7. VwapMultiperiodActor ───────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding VwapMultiperiodActor...", flush=True)
    vwap_mp_actor = reg(_make_vwap_multiperiod_actor(
        registry, data_dir, replay_start_ms, engine=shared_engine,
    ))
    try:
        vwap_mp_actor._seed()
    except Exception as exc:
        logger.debug("VwapMultiperiodActor seed warn: %s", exc)
    if hasattr(vwap_mp_actor, "_last_publish_ts_ms"):
        vwap_mp_actor._last_publish_ts_ms = 0

    # ── 8. PriceLevelsActor ───────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding PriceLevelsActor...", flush=True)
    price_levels_actor = reg(_make_price_levels_actor(
        registry, data_dir, replay_start_ms, engine=shared_engine,
    ))
    try:
        price_levels_actor._seed_from_klines()
    except Exception as exc:
        logger.debug("PriceLevelsActor seed warn: %s", exc)
    if hasattr(price_levels_actor, "_last_publish_ts_ms"):
        price_levels_actor._last_publish_ts_ms = 0

    # ── 9. FundingActor ───────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Wiring FundingActor...", flush=True)
    funding_actor = reg(_make_funding_actor(registry, data_dir, engine=shared_engine))
    # No seeding needed — default absent-data contract publishes None for all keys.
    # When funding mark history is available, seed_mark_events() is called externally.

    # ── 10. NetPositionsActor ─────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Wiring NetPositionsActor...", flush=True)
    net_positions_actor = reg(_make_net_positions_actor(registry, data_dir, replay_start_ms, engine=shared_engine))
    # Passive-load + as-of cursor contract (see NetPositionsActor module/class
    # docstrings): recorded topLongShortPositionRatio rows are loaded once in
    # __init__, filtered to timestamp >= replay_start_ms (drops pre-window
    # backlog so backtest cold-starts like live), then drained incrementally
    # by sim-time via `_drain_up_to()` from `on_trade_tick`/`on_bar`. No bulk
    # seed here — `seed_events()` is test/live-inject only.

    # ── 11. CVDActor ───────────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding CVDActor...", flush=True)
    cvd_actor = reg(_make_cvd_actor(registry, data_dir, replay_start_ms, engine=shared_engine))
    cvd_actor._setup_bar_types()
    cvd_actor._seed_all_from_parquet(replay_start_ms)

    # ── 10. DeltaActor ────────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding DeltaActor...", flush=True)
    delta_actor = reg(_make_delta_actor(registry, data_dir, replay_start_ms, engine=shared_engine))
    delta_actor._setup_bar_types()
    delta_actor._seed_all(replay_start_ms)

    # ── 10a. ChangepointActor ─────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding ChangepointActor...", flush=True)
    changepoint_actor = reg(_make_changepoint_actor(registry, data_dir, engine=shared_engine))
    changepoint_actor._setup_bar_types()
    changepoint_actor._seed_all(replay_start_ms)

    # ── 10b. FlowEmaActor ─────────────────────────────────────────────────────
    # Consumes DeltaSnapshot via subscribe_data/on_data (message bus, FR-CF-1) —
    # not on_bar/on_trade_tick, so it is NOT added to actors_with_bar/actors_tick.
    # Must go through the real Actor.start() lifecycle (not a bare on_start()
    # call) so handle_data() forwards messages once the FSM is RUNNING.
    if verbose:
        print("[RUNNER] Starting FlowEmaActor...", flush=True)
    flow_ema_actor = reg(_make_flow_ema_actor(registry, data_dir, instrument_id, engine=shared_engine))
    flow_ema_actor.start()

    # ── 11. AggressiveOrderTrackerActor ───────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding AggressiveOrderTrackerActor...", flush=True)
    aggressive_actor = reg(_make_aggressive_actor(registry, data_dir, engine=shared_engine))
    for tf in _AGG_TFS:
        aggressive_actor._bar_types[tf] = _agg_bar(instrument_id, tf)

    # ── 12. AbsorptionActor ───────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding AbsorptionActor...", flush=True)
    absorption_actor = reg(_make_absorption_actor(registry, data_dir, replay_start_ms, engine=shared_engine))
    try:
        for tf in _ALL_TFS:
            absorption_actor._bar_types[tf] = _abs_bar(instrument_id, tf)
    except Exception:
        pass
    # PASS 2 fix: this manual-harness path never calls actor.on_start()
    # (register_base() only — see module docstring), so AbsorptionActor's
    # own on_start()-driven self-seed never fires here. Seed explicitly,
    # mirroring VWAPActor._seed_from_klines()/PriceLevelsActor._seed_from_klines()
    # above.
    absorption_actor._seed_all_from_klines()

    # ── 13. ImbalanceActor ────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding ImbalanceActor...", flush=True)
    resolved_imbalance_warmup_trades = _resolve_imbalance_warmup_trades(
        data_dir=Path(data_dir),
        replay_start_ms=replay_start_ms,
        symbol=symbol,
        enabled=imbalance_warmup_enabled,
        lookback_days=imbalance_warmup_lookback_days,
        explicit_trades=imbalance_warmup_trades,
    )
    imbalance_actor = reg(_make_imbalance_actor(registry, data_dir, replay_start_ms,
                                                resolved_imbalance_warmup_trades, engine=shared_engine))
    try:
        for tf in _ALL_TFS:
            imbalance_actor._bar_types[tf] = _imb_bar(instrument_id, tf)
    except Exception:
        pass

    # ── 14. TrappedActor ──────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding TrappedActor...", flush=True)
    trapped_actor = reg(_make_trapped_actor(registry, data_dir, engine=shared_engine))
    for tf in _AGG_TFS:
        trapped_actor._bar_types[tf] = _trap_bar(instrument_id, tf)

    # ── 15. SweepActor ────────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding SweepActor...", flush=True)
    sweep_actor = reg(_make_sweep_actor(registry, data_dir, engine=shared_engine, replay_start_ms=replay_start_ms))
    for tf in _AGG_TFS:
        sweep_actor._bar_types[tf] = _sweep_bar(instrument_id, tf)

    # ── 16. FootprintActor ────────────────────────────────────────────────────
    # Must be registered BEFORE LevelRejectionActor: LevelRejectionActor.on_bar
    # cross-reads footprint_vpoc/vah/val_{1h,4h} from the registry. Nautilus
    # dispatches on_bar in registration order, so Footprint must fire first to
    # publish the current-period values before LevelRejection consumes them.
    if verbose:
        print("[RUNNER] Seeding FootprintActor...", flush=True)
    footprint_actor = reg(_make_footprint_actor(registry, data_dir, replay_start_ms, engine=shared_engine))
    try:
        if getattr(footprint_actor, "_native_slot", None) == "footprint":
            footprint_actor._seed_footprint()
        else:
            footprint_actor._open_all_periods(replay_start_ms)
            footprint_actor._seed_live_bars()
    except Exception as exc:
        logger.debug("FootprintActor seed warn: %s", exc)
    for tf in _ALL_TFS:
        footprint_actor._bar_types[tf] = _fp_bar(instrument_id, tf)

    # ── 17. AggTradeOrderFlowExtrasActor ─────────────────────────────────────
    if verbose:
        print("[RUNNER] Wiring AggTradeOrderFlowExtrasActor...", flush=True)
    aggtrade_extras_actor = reg(_make_extras_actor(registry, data_dir, engine=shared_engine))

    # ── 17b. TradeVelocityActor ────────────────────────────────────────────
    # Event-driven on aggTrade only — no bar subscription, no upstream actor
    # dependency. Not added to actors_with_bar (no on_bar handler).
    if verbose:
        print("[RUNNER] Wiring TradeVelocityActor...", flush=True)
    trade_velocity_actor = reg(_make_velocity_actor(registry, data_dir, engine=shared_engine))

    # ── 18. LevelRejectionActor ───────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding LevelRejectionActor...", flush=True)
    level_rej_actor = reg(_make_level_rejection_actor(registry, data_dir, engine=shared_engine))
    level_rej_actor._setup_bar_types()
    level_rej_actor._seed_all()

    # ── 18b. FlowConfluenceActor ───────────────────────────────────────────────
    # Stateless composite cross-read. Constructed here (symmetry with other
    # orderflow actors) but placed LAST in actors_with_bar below (NOT here in
    # construction order) — see the runtime-order comment near actors_with_bar
    # for why: vol_profile_actor (value_area_state_4h) is deliberately placed
    # near the END of actors_with_bar, after level_rej_actor's slot.
    if verbose:
        print("[RUNNER] Seeding FlowConfluenceActor...", flush=True)
    flow_confluence_actor = reg(_make_flow_confluence_actor(registry, data_dir, engine=shared_engine))
    flow_confluence_actor._setup_bar_types()
    flow_confluence_actor._seed_all()

    # ── 18. OISignalsActor ────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding OISignalsActor...", flush=True)
    oi_signals_actor = reg(_make_oi_signals_actor(registry, data_dir, engine=shared_engine))
    oi_signals_actor._setup_bar_types()
    oi_signals_actor._seed_all()

    # ── 19. LiquidationActor ───────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Wiring LiquidationActor...", flush=True)
    liquidation_actor = reg(_make_liquidation_actor(registry, data_dir, replay_start_ms, engine=shared_engine))
    # Passive-load + as-of cursor contract (see LiquidationActor module/class
    # docstrings): recorded forceOrder events are loaded once in __init__,
    # filtered to timestamp >= replay_start_ms (drops pre-window backlog so
    # backtest cold-starts like live), then drained incrementally by sim-time
    # via `_drain_up_to()` from `on_trade_tick`/`on_bar`. No bulk seed here.
    # `seed_events()` remains for unit tests / live injection only.

    # ── 20. TechnicalIndicatorsActor (Módulo 3.3) ─────────────────────────────
    if verbose:
        print("[RUNNER] Wiring TechnicalIndicatorsActor (Módulo 3.3)...", flush=True)
    technical_actor = reg(_make_technical_actor(registry, engine=shared_engine))
    # Pre-build bar_type_map without calling on_start() (no msgbus available here)
    from backend_nautilus.indicators.technical.technical_actor import _TF_TO_BAR_SPEC
    for tf_key, (step, agg) in _TF_TO_BAR_SPEC.items():
        from nautilus_trader.model.data import BarSpecification, BarType
        from nautilus_trader.model.enums import PriceType
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(instrument_id, spec)
        technical_actor._bar_type_map[str(bt)] = tf_key

    # ── Actor lists ───────────────────────────────────────────────────────────
    # Order: indicator Actors FIRST; strategy appended by build_strategy().
    actors_with_bar = [
        vwap_actor,         # 1D bar close
        ohlcv_actor,        # all TFs (must fire before strategy)
        bar_stats_actor,    # all TFs (bar_stats_4h_history critical for market mode)
        gen_accum_actor,    # all TFs
        funding_actor,      # 1h bar close (funding snapshot publication)
        net_positions_actor,  # 1h bar close (net positions snapshot publication)
        cvd_actor,          # all TFs (cvd_divergence_4h for market mode)
        delta_actor,        # all TFs
        changepoint_actor,  # all TFs (reads delta_{tf}, published just above)
        aggressive_actor,
        absorption_actor,
        imbalance_actor,
        trapped_actor,
        sweep_actor,
        footprint_actor,
        aggtrade_extras_actor,
        level_rej_actor,
        oi_signals_actor,
        liquidation_actor,  # bar-close period publication (5m/15m/1h)
        vol_profile_actor,  # internal boundary detection
        vwap_mp_actor,      # internal boundary detection
        price_levels_actor,
        technical_actor,    # Módulo 3.3 — bar-based technical indicators (fire before strategy)
        # FlowConfluenceActor MUST be LAST here (after technical_actor), NOT
        # near level_rej_actor's FULL_ACTOR_ORDER name-slot — vol_profile_actor
        # (value_area_state_4h) fires near the END of this list, AFTER
        # level_rej_actor. Placing FlowConfluenceActor last guarantees all 6
        # upstream producers (VWAPActor, CVDActor, DeltaActor, AbsorptionActor,
        # GeneralAccumulatorsActor, VolumeProfileActor) have already published
        # this cycle. Do NOT move this next to level_rej_actor above — that
        # would silently read a one-cycle-stale value_area_state_4h.
        flow_confluence_actor,
        # strategy appended last by build_strategy()
    ]

    actors_tick = [
        vwap_actor,
        ohlcv_actor,
        bar_stats_actor,
        gen_accum_actor,
        funding_actor,      # throttled publish at 500ms sim-time
        net_positions_actor,  # throttled publish at 500ms sim-time
        oi_tracker_actor,
        vol_profile_actor,
        vwap_mp_actor,
        price_levels_actor,
        cvd_actor,
        delta_actor,
        aggressive_actor,
        absorption_actor,
        imbalance_actor,
        trapped_actor,
        sweep_actor,
        footprint_actor,
        aggtrade_extras_actor,
        trade_velocity_actor,
        level_rej_actor,
        oi_signals_actor,
        liquidation_actor,  # throttled publish at 250ms sim-time
        # technical_actor is bar-based only — NOT in actors_tick (no on_trade_tick needed)
        # strategy appended last by build_strategy()
    ]

    # H2 guard: catch drift between actors_with_bar/actors_tick and
    # actor_planner.FULL_ACTOR_ORDER. flow_ema_actor is constructed above but
    # deliberately absent from BOTH lists (message-bus consumer, FR-CF-1) —
    # included here explicitly so the canonical set stays complete.
    _bar_names = {_canonical_actor_name(a) for a in actors_with_bar}
    _tick_names = {_canonical_actor_name(a) for a in actors_tick}
    _constructed_names = _bar_names | _tick_names | {_canonical_actor_name(flow_ema_actor)}
    _assert_canonical_actor_set(list(_constructed_names), context="build_registry_and_actors")

    # L1 follow-up: per-actor bar/tick routing guard — catches an actor
    # silently dropped from only ONE of actors_with_bar/actors_tick, which the
    # union-based set-equality check above cannot detect.
    _assert_actor_routing(_bar_names, _tick_names, context="build_registry_and_actors")

    # Clear shared klines cache after actor seeding — the raw 1m DataFrame
    # was used for warmup and is no longer needed for the replay loop.
    from backend_nautilus.data.klines import clear_klines_cache

    clear_klines_cache()

    return registry, actors_with_bar, actors_tick


def build_strategy(
    registry: Any,
    instrument_id: Any,
    strategies_dir: str,
    backtest_config: Any,
    actors_with_bar: list,
    actors_tick: list,
    depth_active: bool = False,
) -> Any:
    """Wire YAMLSignalStrategy (Actor 19) and append it to both actor lists.

    Mutates actors_with_bar and actors_tick in-place (appends strategy last).

    `depth_active` (PR1, A1): this compat/legacy replay path
    (`build_registry_and_actors`) never instantiates depth actors — there is
    no `actor_plan` here to derive the flag from — so the default False is
    always correct today. The parameter exists so a future depth-aware caller
    of this path does not silently regress; it is NOT wired to a plan yet.

    Returns the wired YAMLSignalStrategy instance.
    """
    from nautilus_trader.model.data import BarType, BarSpecification
    from nautilus_trader.model.enums import BarAggregation, PriceType

    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.exit_manager import ExitManager
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy, YAMLSignalStrategyConfig,
        _5M_STEP, _5M_AGG, _4H_STEP, _4H_AGG,
    )
    from backend_nautilus.backtest.simulator import TradeSimulator

    config_strat = YAMLSignalStrategyConfig(
        strategies_dir=strategies_dir,
        registry=registry,
        backtest_mode="precise",
        depth_active=depth_active,
        backtest_config=backtest_config,
        strategy_name=getattr(backtest_config, "strategy_name", None),
    )
    strat = YAMLSignalStrategy(config_strat)

    # Wire sub-components manually (no Nautilus kernel)
    bridge = RegistryBridge(registry, mode="precise", depth_active=depth_active)
    strat._bridge = bridge

    mm = MarketModeClassifier(bridge)
    mm._backtest_mode = True
    strat._market_mode = mm

    ce = ContextEvaluator(bridge, mm)
    ce._backtest_mode = True
    strat._context_evaluator = ce

    te = TriggerEvaluator(bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    strat._trigger_evaluator = te
    strat._freshness_tracker = None  # backtest replay is deterministic; freshness is live-only

    strat._strategies = load_strategies(
        strategies_dir,
        strategy_name=getattr(backtest_config, "strategy_name", None),
    )

    # Bar type routing
    strat._bar_type_5m = BarType(
        instrument_id, BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST),
    )
    strat._bar_type_4h = BarType(
        instrument_id, BarSpecification(_4H_STEP, _4H_AGG, PriceType.LAST),
    )

    # Wire TradeSimulator and ExitManager
    strat._sim = TradeSimulator(backtest_config)
    strat._exit_manager = ExitManager(registry=bridge, freshness_tracker=None)
    strat._exit_manager._backtest_mode = True
    strat._current_position = None
    strat._last_eval_ms = 0.0
    strat._last_day = -1

    # Append strategy LAST to both actor lists
    actors_with_bar.append(strat)
    actors_tick.append(strat)

    return strat


def build_raw_actors_and_strategy(
    registry: Any,
    data_dir: Path,
    instrument_id: Any,
    replay_start_ms: int,
    strategies_dir: str,
    backtest_config: Any,
    live_mode: bool = False,
    verbose: bool = False,
    actor_plan: Any = None,
    execution_mode: str | None = None,
    cache_build: bool = False,
    force_layering_actor: bool = False,
    preloaded_strategies: Any = None,
    validated_l2: ValidatedL2Context | None = None,
) -> tuple[list[Any], Any | BoundL2Composition]:
    """Instantiate Actor/Strategy objects for a real Nautilus kernel.

    Unlike build_registry_and_actors(), this does NOT call register_base() and
    does NOT seed actors manually. BacktestEngine/TradingNode owns lifecycle,
    registration, subscriptions, and on_start() dispatch.

    If actor_plan (ActorPlan) is provided, only needed actors are instantiated.
    Otherwise, the full canonical set of 27 actors is used.

    `force_layering_actor` (Phase 6, raw-L2 depth feed pilot): the LIVE rail
    (`scripts/run_live_nautilus.py`) always passes `actor_plan=None` (the
    canonical "no dep-plan pruning" invariant — see `_build_actors_and_
    strategy`'s own docstring), so the normal `actor_plan is not None and
    "LayeringActor" in set(actor_plan.actors)` gate below can never fire for
    live. This flag is the ONLY way live can pull in `LayeringActor`
    additively WITHOUT breaking that invariant (an `actor_plan` would prune
    every other actor down to just what THAT plan needs). The live caller
    computes it once via `actor_planner.plan_for_strategies([strategy])` —
    same detection helper the backtest/Cribado rails already use — and
    forwards it here. Never set by backtest/Cribado callers (they rely on
    `actor_plan` for this instead); default False preserves byte-identical
    behavior for every existing caller.

    If `cache_build=True`, the actor plan is asserted to be the full canonical
    27-actor `FULL_ACTOR_ORDER` before any actor is constructed; cache builders
    set this, backtest and live do not (design D3, Tier 2b). This makes the
    shared builder seam itself authoritative for the full-canonical-plan guard
    in a cache-build context, in addition to the pre-call assert each cache
    builder already performs (belt-and-suspenders).

    `cache_verify.py` is intentionally excluded from `cache_build=True` — it is
    read-only (in-memory fresh replay comparison, never writes a cache
    artifact), same rationale as the existing comment at
    `scripts/build_cache_nautilus.py:214-215`.
    """
    refreshing_wanted = actor_plan is not None and "RefreshingActor" in actor_plan.actors
    if live_mode and refreshing_wanted:
        raise ValueError("RefreshingActor is observation-only in live mode")
    if validated_l2 is not None:
        from backend_nautilus.backtest.l2_manifest import ValidatedL2Context
        if not isinstance(validated_l2, ValidatedL2Context):
            raise ValueError("validated L2 context identity is invalid")
        from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
        plan = plan_for_strategies(
            validated_l2.loaded_strategy.strategies.values(), mode="precise", planner_mode=PlannerMode.STRICT,
            include_context=False,
        )
        if plan.unsupported:
            raise ValueError("bound L2 strategy has unsupported actor sources")
        if any(ref.module == "general" and ref.indicator == "ohlcv_close" for ref in getattr(plan, "indicator_refs", ())):
            raise ValueError("bound L2 actor requires unbound legacy-kline/OI sources")
        if "TechnicalIndicatorsActor" in plan.actors and "OHLCVActor" not in plan.actors:
            plan.actors.insert(0, "OHLCVActor")
        requirements = {"OHLCVActor": {"agg_trade", "bar_types"}, "TechnicalIndicatorsActor": {"bar_types"}}
        satisfied = {"agg_trade", "bar_types", "checkpoint", "diff"}
        missing = [name for name in plan.actors if requirements.get(name, {"external"}) - satisfied]
        if missing:
            raise ValueError("bound L2 actor requires unbound external data: " + ", ".join(missing))
        from backend_nautilus.backtest.actor_planner import native_engine_selection
        shared_engine = None
        if native_engine_selection():
            from backend_nautilus.indicators.native_engine_actor import load_native, NATIVE_ENGINE_SHA256
            shared_engine = load_native(NATIVE_ENGINE_SHA256).IndicatorEngine()
        def make_ohlcv():
            return _make_ohlcv_actor(registry, engine=shared_engine)
        def make_technical():
            return _make_technical_actor(registry, engine=shared_engine)
        factories = {"OHLCVActor": make_ohlcv, "TechnicalIndicatorsActor": make_technical}
        return [factories[name]() for name in plan.actors], BoundL2Composition(
            validated_l2, validated_l2.loaded_strategy, plan, _BOUND_L2_COMPOSITION_PROVENANCE,
        )

    if cache_build:
        from backend_nautilus.backtest.cache_build_core import assert_full_canonical_plan

        assert_full_canonical_plan(actor_plan)
    from backend_nautilus.indicators.general.vwap_actor import VWAPActor
    from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
    from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor
    from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
    from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
    from backend_nautilus.indicators.general.volume_profile_actor import VolumeProfileActor
    from backend_nautilus.indicators.general.vwap_multiperiod_actor import VwapMultiperiodActor
    from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsActor
    from backend_nautilus.indicators.general.funding_actor import FundingActor
    from backend_nautilus.indicators.general.net_positions_actor import NetPositionsActor
    from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
    from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
    from backend_nautilus.indicators.orderflow.changepoint_actor import ChangepointActor
    from backend_nautilus.indicators.orderflow.flow_ema_actor import FlowEmaActor
    from backend_nautilus.indicators.orderflow.aggressive_actor import AggressiveOrderTrackerActor
    from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor
    from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor
    from backend_nautilus.indicators.orderflow.trapped_actor import TrappedActor
    from backend_nautilus.indicators.orderflow.sweep_actor import SweepActor
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    from backend_nautilus.indicators.orderflow.flow_confluence_actor import FlowConfluenceActor
    from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
    from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor
    from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import AggTradeOrderFlowExtrasActor
    from backend_nautilus.indicators.orderflow.trade_velocity_actor import TradeVelocityActor
    from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )
    from backend_nautilus.signals.strategy_loader import load_strategies

    loaded_for_plan = load_strategies(
        strategies_dir,
        strategy_name=getattr(backtest_config, "strategy_name", None),
    )
    resolved_imbalance_warmup_trades = _resolve_imbalance_warmup_trades(
        data_dir=Path(data_dir),
        replay_start_ms=replay_start_ms,
        symbol=getattr(backtest_config, "symbol", "btcusdt"),
        enabled=bool(getattr(backtest_config, "imbalance_warmup_enabled", False)),
        lookback_days=int(getattr(backtest_config, "imbalance_warmup_lookback_days", 0)),
        explicit_trades=getattr(backtest_config, "imbalance_warmup_trades", None),
    )

    # Determine which actor names are needed
    if actor_plan is not None:
        needed = set(actor_plan.actors)
        if verbose:
            logger.info("Using dependency actor plan: %d actors", len(needed))
    else:
        needed = None  # signal: use all actors

    def _include(name: str) -> bool:
        return needed is None or name in needed

    # ── Actor factory in canonical order ──
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    shared_engine = None
    if native_engine_selection():
        from backend_nautilus.indicators.native_engine_actor import load_native, NATIVE_ENGINE_SHA256
        shared_engine = load_native(NATIVE_ENGINE_SHA256).IndicatorEngine()
    ohlcv_actor = _make_ohlcv_actor(registry, data_dir, engine=shared_engine)
    price_levels_actor = _make_price_levels_actor(registry, data_dir, replay_start_ms, engine=shared_engine)
    aggressive_actor = _make_aggressive_actor(registry, data_dir, engine=shared_engine)
    shared_engine = shared_engine or getattr(aggressive_actor, "_engine", None)
    vwap_mp_actor = _make_vwap_multiperiod_actor(registry, data_dir, replay_start_ms, engine=shared_engine)
    shared_engine = shared_engine or getattr(vwap_mp_actor, "_engine", None)
    bar_stats_actor = _make_bar_stats_actor(registry, data_dir, engine=shared_engine)
    shared_engine = shared_engine or getattr(bar_stats_actor, "_engine", None)
    vol_profile_actor = _make_volume_profile_actor(registry, data_dir, replay_start_ms, engine=shared_engine)
    shared_engine = shared_engine or getattr(vol_profile_actor, "_engine", None)
    sweep_actor = _make_sweep_actor(registry, data_dir, engine=shared_engine, replay_start_ms=replay_start_ms)
    shared_engine = shared_engine or getattr(sweep_actor, "_engine", None)
    footprint_actor = _make_footprint_actor(registry, data_dir, replay_start_ms, engine=shared_engine)
    actor_factories: list[tuple[str, Any]] = [
        ("VWAPActor", _make_vwap_actor(registry, data_dir, replay_start_ms, engine=shared_engine)),
        ("OHLCVActor", ohlcv_actor),
        ("BarStatsActor", bar_stats_actor),
        ("GeneralAccumulatorsActor", _make_general_accumulators_actor(registry, data_dir, replay_start_ms, engine=shared_engine)),
        # live_mode=True → date_from_ms=0 seeds all available OI history for maximum
        # warmup (live REST polling supplements from here). Backtest uses replay_start_ms
        # to avoid seeding OI data beyond the replay window. ONE intentional difference.
        ("OITrackerActor", _make_oi_tracker_actor(registry, data_dir, (0 if live_mode else replay_start_ms), engine=shared_engine)),
        ("VolumeProfileActor", vol_profile_actor),
        ("VwapMultiperiodActor", vwap_mp_actor),
        ("PriceLevelsActor", price_levels_actor),
        ("FundingActor", _make_funding_actor(registry, data_dir, engine=shared_engine)),
        ("NetPositionsActor", _make_net_positions_actor(registry, data_dir, replay_start_ms, engine=shared_engine)),
        ("CVDActor", _make_cvd_actor(registry, data_dir, None if live_mode else replay_start_ms, engine=shared_engine)),
        ("DeltaActor", _make_delta_actor(registry, data_dir, None if live_mode else replay_start_ms, engine=shared_engine)),
        ("ChangepointActor", _make_changepoint_actor(registry, data_dir, engine=shared_engine)),
        ("FlowEmaActor", _make_flow_ema_actor(registry, data_dir, instrument_id, engine=shared_engine)),
        ("AggressiveOrderTrackerActor", aggressive_actor),
        ("AbsorptionActor", _make_absorption_actor(registry, data_dir, replay_start_ms, engine=shared_engine)),
        ("ImbalanceActor", _make_imbalance_actor(registry, data_dir, replay_start_ms,
                                                  resolved_imbalance_warmup_trades, engine=shared_engine)),
        ("TrappedActor", _make_trapped_actor(registry, data_dir, engine=shared_engine)),
        ("SweepActor", sweep_actor),
        ("FootprintActor", footprint_actor),
        ("AggTradeOrderFlowExtrasActor", _make_extras_actor(registry, data_dir, engine=shared_engine)),
        ("TradeVelocityActor", _make_velocity_actor(registry, data_dir, engine=shared_engine)),
        ("LevelRejectionActor", _make_level_rejection_actor(registry, data_dir, engine=shared_engine)),
        ("FlowConfluenceActor", _make_flow_confluence_actor(registry, data_dir, engine=shared_engine)),
        ("OISignalsActor", _make_oi_signals_actor(registry, data_dir, engine=shared_engine)),
        ("LiquidationActor", _make_liquidation_actor(registry, data_dir, replay_start_ms, engine=shared_engine)),
        ("TechnicalIndicatorsActor", _make_technical_actor(registry, engine=shared_engine)),
    ]

    # H2 guard: catch drift between this factory list, _RAW_ACTOR_FACTORY_NAMES,
    # and actor_planner.FULL_ACTOR_ORDER BEFORE any actor_plan filtering is
    # applied — i.e. against the full canonical source list, not the (possibly
    # reduced) `actors` below.
    _factory_names = [name for name, _ in actor_factories]
    _assert_raw_factory_order(
        _factory_names,
        expected=list(_RAW_ACTOR_FACTORY_NAMES),
        context="build_raw_actors_and_strategy",
    )
    _assert_canonical_actor_set(_factory_names, context="build_raw_actors_and_strategy")

    actors = [factory for name, factory in actor_factories if _include(name)]

    # DepthSnapshotActor — additive/gated ONLY (design D2/D6). Never included
    # via the "actor_plan is None → use all actors" fallback: it must be
    # explicitly present in actor_plan.actors (a dom_*-referencing strategy
    # pulled it in via actor_planner.py's dependency-aware plan). This keeps
    # the canonical 27-actor plan intact for every non-depth build, including
    # callers that pass actor_plan=None.
    if actor_plan is not None and "DepthSnapshotActor" in set(actor_plan.actors):
        from backend_nautilus.indicators.depth.depth_actor import DepthSnapshotActor

        actors.append(DepthSnapshotActor(registry=registry, instrument_id=instrument_id))

    # WallActor — additive/gated ONLY (design §7, slice 2 PR1), mirrors the
    # DepthSnapshotActor append above. Never included via the "actor_plan is
    # None -> use all actors" fallback; must be explicitly pulled in by a
    # wall-key-referencing strategy via actor_planner.py.
    if actor_plan is not None and "WallActor" in set(actor_plan.actors):
        from backend_nautilus.indicators.depth.wall_actor import WallActor

        actors.append(WallActor(registry=registry, instrument_id=instrument_id))

    # StackingActor — additive/gated ONLY (design §7, slice 2 PR2), mirrors
    # the DepthSnapshotActor/WallActor appends above. Never included via the
    # "actor_plan is None -> use all actors" fallback; must be explicitly
    # pulled in by a stacking-key-referencing strategy via actor_planner.py.
    if actor_plan is not None and "StackingActor" in set(actor_plan.actors):
        from backend_nautilus.indicators.depth.stacking_actor import StackingActor

        actors.append(StackingActor(registry=registry, instrument_id=instrument_id,
                                    publish_unavailable_refreshing=not refreshing_wanted))

    # ExhaustionActor — additive/gated ONLY (design §7, slice 2 PR3), mirrors
    # the DepthSnapshotActor/WallActor/StackingActor appends above. Never
    # included via the "actor_plan is None -> use all actors" fallback; must
    # be explicitly pulled in by an exhaustion-key-referencing strategy via
    # actor_planner.py.
    if actor_plan is not None and "ExhaustionActor" in set(actor_plan.actors):
        from backend_nautilus.indicators.depth.exhaustion_actor import ExhaustionActor

        actors.append(ExhaustionActor(registry=registry, instrument_id=instrument_id))

    # LayeringActor — additive/gated ONLY (Phase 5, raw-L2 depth feed pilot),
    # mirrors the DepthSnapshotActor/WallActor/StackingActor/ExhaustionActor
    # appends above. Never included via the "actor_plan is None -> use all
    # actors" fallback UNLESS `force_layering_actor` is explicitly set (the
    # live rail's own additive escape hatch — see this function's docstring);
    # for backtest/Cribado, must be explicitly pulled in by a layering-key-
    # referencing strategy via actor_planner.py. Unlike its siblings, this
    # actor consumes `RawL2Snapshot` (raw-L2 feed, RAW_L2_ACTORS), not
    # `BucketedDepthSnapshot` — the feed-routing split (feed_raw_l2_for_day_
    # if_active vs feed_depth_for_day_if_active) already guarantees the
    # correct stream reaches it on backtest (Phase 3); live feeds it via
    # `LiveL2FeedThread` direct injection (Phase 6).
    _layering_wanted = (
        actor_plan is not None and "LayeringActor" in set(actor_plan.actors)
    ) or force_layering_actor
    if _layering_wanted:
        from backend_nautilus.indicators.depth.layering_actor import LayeringActor

        actors.append(LayeringActor(registry=registry, instrument_id=instrument_id))

    # Exact-price detectors are additive only: never enter the canonical
    # fallback/cache build or inherit the live Layering override.
    if actor_plan is not None and "PullingActor" in actor_plan.actors:
        from backend_nautilus.indicators.depth.pulling_actor import PullingActor

        actors.append(PullingActor(registry=registry, instrument_id=instrument_id))
    if actor_plan is not None and "SpoofingActor" in actor_plan.actors:
        from backend_nautilus.indicators.depth.spoofing_actor import SpoofingActor

        actors.append(SpoofingActor(registry=registry, instrument_id=instrument_id))
    if actor_plan is not None and "FlippingActor" in actor_plan.actors:
        from backend_nautilus.indicators.depth.flipping_actor import FlippingActor

        actors.append(FlippingActor(registry=registry, instrument_id=instrument_id))
    if actor_plan is not None and "LTHTActor" in actor_plan.actors:
        from backend_nautilus.indicators.depth.ltht_actor import LTHTActor

        actors.append(LTHTActor(registry=registry, instrument_id=instrument_id))
    if actor_plan is not None and "PassiveAbsorptionActor" in actor_plan.actors:
        from backend_nautilus.indicators.depth.passive_absorption_actor import PassiveAbsorptionActor

        actors.append(PassiveAbsorptionActor(registry=registry, instrument_id=instrument_id))
    if actor_plan is not None and "PayMovementActor" in actor_plan.actors:
        from backend_nautilus.indicators.depth.pay_movement_actor import PayMovementActor

        actors.append(PayMovementActor(registry=registry, instrument_id=instrument_id))

    if refreshing_wanted:
        from backend_nautilus.indicators.depth.refreshing_actor import RefreshingActor

        actors.append(RefreshingActor(registry=registry, instrument_id=instrument_id))

    # Resolve execution_mode: explicit param wins (live wrapper passes
    # live_config.execution_mode, e.g. from CLI --execution-mode override).
    # Backtest callers pass None → fall through to backtest_config attribute.
    # Silent-regression guard: live sim_config does NOT carry the CLI override,
    # only live_config.execution_mode does — so the explicit param is required.
    exec_mode = (
        execution_mode
        if execution_mode is not None
        else getattr(backtest_config, "execution_mode", "compat_fixed_slippage")
    )
    # depth_active (PR1, A1): plan-derived, mirrors the DepthSnapshotActor/
    # WallActor/StackingActor/ExhaustionActor gating above — true only when
    # the active ActorPlan actually pulled in a SCREENING-tier depth actor.
    # `actor_plan=None` (canonical 27-actor fallback) never includes depth
    # actors, so depth_active is correctly False there too.
    #
    # Uses `depth_actor_trust_tiers` (depth-only subset), NOT the general
    # `actor_trust_tiers` — a changepoint-only plan carries `ChangepointActor`
    # in `actor_trust_tiers` (SCREENING, for promotion honesty) but needs no
    # depth data feed at all. Reading the general property here would wrongly
    # flip `depth_active` True for a changepoint-only plan, activating
    # RegistryBridge's "depth" module and DepthSnapshotActor-shaped wiring for
    # a strategy that never planned any depth actor (Round-2 regression fix).
    #
    # `or force_layering_actor` (Phase 6): live's additive escape hatch above
    # bypasses `actor_plan` entirely for LayeringActor, so `depth_active` must
    # be told about it explicitly here too — otherwise a live strategy that
    # only needs LayeringActor would get the actor instantiated but never
    # activate RegistryBridge's "depth" module evaluator.
    depth_active = bool(
        (actor_plan is not None and actor_plan.depth_actor_trust_tiers) or force_layering_actor
    )
    strat_config = YAMLSignalStrategyConfig(
        strategies_dir=strategies_dir,
        registry=registry,
        backtest_mode="precise",
        depth_active=depth_active,
        backtest_config=backtest_config,
        live_mode=live_mode,
        strategy_name=getattr(backtest_config, "strategy_name", None),
        execution_mode=exec_mode,
        preloaded_strategies=preloaded_strategies,
    )
    strategy = YAMLSignalStrategy(strat_config)

    if verbose:
        logger.info("Built %d raw Nautilus actors + strategy", len(actors))
    return actors, strategy


def add_depth_data_to_engine(
    engine: Any,
    data_dir: str,
    symbol: str,
    date_from: str,
    date_to: str,
) -> int:
    """Feed `BucketedDepthSnapshot` into a native `BacktestEngine` (native path).

    Loads depth via `DataLoader.load_depth()` (already sorted by `ts_init`,
    Task 3.1/PR1) and calls `engine.add_data(...)` — the engine sorts/
    interleaves by `ts_init` with trades/bars automatically, the same
    mechanism already used for `engine.add_data(trade_ticks_from_df(...))`
    (`cache_build_core.py`). No manual merge-sort or `run_replay_loop` change
    is needed for depth in this slice (design D4 consequence).

    PR1 fix — each snapshot MUST be wrapped in `CustomData(data_type=...,
    data=snapshot)` before being handed to `engine.add_data(...)`.
    `BucketedDepthSnapshot` is a custom (non-built-in) `Data` subtype; the
    `BacktestEngine`/`DataEngine` dispatcher only recognizes the built-in
    market data types (TradeTick/QuoteTick/Bar/...) plus `CustomData` — a
    raw custom `Data` instance is rejected at `engine.run()` time with
    `[ERROR] DataEngine: Cannot handle data: unrecognized type
    BucketedDepthSnapshot` (confirmed empirically; silent — does not raise,
    the day's data is simply dropped and the actor never receives it).

    Caller is responsible for constructing `engine` and having already added
    trades/bars; this only adds the depth stream. Missing depth_snapshots
    parquet for the range is not an error — `load_depth()` returns an empty
    list and this function is then a no-op (spec "Missing depth data does not
    break trade replay").

    Returns the number of `BucketedDepthSnapshot` instances added.
    """
    from nautilus_trader.model.data import CustomData, DataType
    from nautilus_trader.model.identifiers import ClientId

    from backend_nautilus.backtest.data_loader import DataLoader
    from backend_nautilus.data.depth_data import BucketedDepthSnapshot

    loader = DataLoader(data_dir=str(data_dir))
    depths = loader.load_depth(date_from, date_to, symbol=symbol)
    if depths:
        depth_data_type = DataType(BucketedDepthSnapshot)
        wrapped = [CustomData(data_type=depth_data_type, data=d) for d in depths]
        # `CustomData` (the wrapper, not the wrapped snapshot) has no
        # `instrument_id` of its own, so `BacktestEngine.add_data()` requires
        # an explicit `client_id` (see its own ValueError otherwise). Venue
        # name matches every production venue add ("BINANCE",
        # `run_backtest_nautilus.py`/`engine_runner.py`'s
        # `engine.add_venue(venue=Venue("BINANCE"), ...)`).
        engine.add_data(wrapped, client_id=ClientId("BINANCE"), sort=False)
    return len(depths)


def add_depth_snapshots_window_to_engine(
    engine: Any,
    depths: list,
    window_start_ns: int,
    window_end_ns: int,
    *,
    inclusive_end: bool = False,
) -> int:
    """Feed a time-sliced sub-window of an ALREADY-LOADED `BucketedDepthSnapshot`
    list into the engine (JD round1 dayloop fix).

    Companion to `add_depth_data_to_engine` for the sub-window chunked
    day-loop: the caller loads a day's depth list ONCE via
    `DataLoader.load_depth(day_str, day_str, ...)` (cheap — depth snapshots
    are 5min-grain, ~288 rows/day, never the OOM driver) and slices it per
    outer sub-window here instead of re-querying per window. `inclusive_end`
    must be True on the LAST sub-window of a day so a snapshot whose
    `ts_init` lands exactly on the day boundary (same edge case
    `_filter_catalog_day_boundary` handles for bars) is never silently
    dropped — every row in `depths` is fed to the engine in EXACTLY one
    window across a full day's sub-window loop, matching
    `add_depth_data_to_engine`'s whole-day "add everything once" contract.

    Returns the number of snapshots added this window.
    """
    from nautilus_trader.model.data import CustomData, DataType
    from nautilus_trader.model.identifiers import ClientId

    from backend_nautilus.data.depth_data import BucketedDepthSnapshot

    if inclusive_end:
        window = [d for d in depths if window_start_ns <= d.ts_init <= window_end_ns]
    else:
        window = [d for d in depths if window_start_ns <= d.ts_init < window_end_ns]
    if window:
        depth_data_type = DataType(BucketedDepthSnapshot)
        wrapped = [CustomData(data_type=depth_data_type, data=d) for d in window]
        engine.add_data(wrapped, client_id=ClientId("BINANCE"), sort=False)
    return len(window)


def feed_depth_for_day_if_active(
    engine: Any,
    depth_active: bool,
    data_dir: str,
    symbol: str,
    day_str: str,
) -> int:
    """Per-day gated depth feed — the single call site both production run
    loops in `scripts/run_backtest_nautilus.py` use (catalog loop and
    non-catalog loop), so the gating predicate and the feed call can never
    drift apart between the two loops (Task 1.3/1.4).

    `depth_active` MUST be pre-computed by the caller as
    `dependency_plan_active and bool(plan.depth_actor_trust_tiers)` — i.e. true
    only when the dependency actor plan is the one actually driving
    `build_raw_actors_and_strategy` (see `run_backtest_nautilus.py`:
    `actor_plan=plan if dependency_plan_active else None`) AND that plan
    contains at least one depth actor (DepthSnapshotActor/WallActor/
    StackingActor/ExhaustionActor). This keeps this function a thin,
    side-effect-free feeder — no re-derivation of the gate, no coupling to
    `argparse.Namespace` — while guaranteeing non-depth backtests never call
    `engine.add_data` for depth (byte-identical add_data sequence, spec
    "no depth actor => feeder is never invoked").

    A no-op (returns 0, never calls `engine.add_data`) when `depth_active`
    is False OR no `depth_snapshots` parquet exists for `day_str` (handled
    by `add_depth_data_to_engine` -> `DataLoader.load_depth`).
    """
    if not depth_active:
        return 0
    return add_depth_data_to_engine(engine, str(data_dir), symbol, day_str, day_str)


# ── Raw-L2 engine feed batching (JD round1 fix, CRITICAL 2 — PARTIAL) ──────
# Streams `iter_raw_l2()` into the engine in <=20min-worth-of-samples
# batches (mirrors data_loader.py's `_RAW_L2_SUB_WINDOW_MS`, design D2)
# instead of materializing the WHOLE requested range as one Python list
# before a single `engine.add_data()` call. The CRITICAL 2 OOM: a full day
# at the default 100ms grid is 864,000 full-per-price `RawL2Snapshot`
# objects; a CLAUDE.md-documented ~1000-level/side REST-seeded book measures
# ~28GB+ resident for that (empirically measured — see
# `test_raw_l2_day_scale_load.py::TestListPathEngineFeedRAMBound`).
#
# HONEST SCOPE OF THIS FIX: this bounds the PYTHON-SIDE transient peak — at
# most one batch's worth of `RawL2Snapshot`/`CustomData` objects is ever
# resident in this function at once (a real, measured reduction: from
# O(day) to O(20min) on the loader side). It does NOT bound the Nautilus
# `BacktestEngine`'s OWN internal accumulation across all batches of the
# SAME day: every batch is still `add_data()`-ed (and accumulates inside the
# engine) before the caller (`scripts/run_backtest_nautilus.py`'s per-day
# loop) issues a single end-of-day `engine.sort_data()` +
# `engine.run(streaming=True)` + `engine.clear_data()` AFTER this function
# returns — so full-day engine-side RAM for the raw-L2 stream is still
# O(day), not O(20min).
#
# Empirically confirmed (throwaway probe against the real `BacktestEngine`,
# JD fix round1): `engine.run(streaming=True)` drains ALL currently-loaded
# (unconsumed) data to exhaustion on every call, regardless of which
# `add_data()` call it came from. Closing the engine-side gap would require
# this function to itself call `engine.run(streaming=True)` +
# `engine.clear_data()` per batch — but ticks/bars/bucketed-depth for the
# WHOLE day are already `add_data()`-ed by the caller BEFORE this function
# is invoked (see `scripts/run_backtest_nautilus.py`'s day-loop), so an
# internal run()/clear() cycle here would either (a) drain and discard those
# already-loaded ticks/bars in the FIRST batch's run() call, corrupting the
# day's trade replay, or (b) leave the caller's own subsequent
# `engine.run(streaming=True)` call with nothing loaded (`ValueError`, empty
# data). Genuinely bounding the engine-side accumulation requires chunking
# ticks/bars/depth to the SAME sub-window granularity in that script's
# day-loop too — OUT OF SCOPE for this fix unit (data_loader.py/
# engine_runner.py only). Escalated as a design decision — see engram topic
# "sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round1-loader".
_RAW_L2_ENGINE_BATCH_MS = 20 * 60 * 1000


def iter_raw_l2_engine_batches(
    data_dir: str,
    symbol: str,
    date_from: str,
    date_to: str,
    sample_interval_ms: int = 100,
):
    """Generator yielding `_RAW_L2_ENGINE_BATCH_MS`-sized batches (list of
    `CustomData`-wrapped `RawL2Snapshot`) from `DataLoader.iter_raw_l2()`.

    Extracted from `add_raw_l2_data_to_engine` (JD round1 dayloop fix) so the
    SAME batching mechanism/boundaries can be driven either (a) by that
    function — which `engine.add_data()`s every batch with no run()/
    clear_data() interleaving, for whole-day/test callers — or (b) directly
    by `scripts/run_backtest_nautilus.py`'s sub-window day-loop, which pulls
    ONE batch per outer sub-window and interleaves a
    `engine.run(streaming=True)` + `engine.clear_data()` cycle between
    batches to bound the engine's OWN internal accumulation (the CRITICAL 2
    residual — see engram topic
    "sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round1-dayloop").

    At the default `sample_interval_ms=100`, a single UTC day yields exactly
    72 batches (`86_400_000 / _RAW_L2_ENGINE_BATCH_MS`, no remainder) —
    callers that align an outer per-day loop to the SAME 20min grid (anchored
    at the same day-start) get an exact 1:1 batch-to-sub-window
    correspondence with no drift.
    """
    from nautilus_trader.model.data import CustomData, DataType

    from backend_nautilus.backtest.data_loader import DataLoader
    from backend_nautilus.data.depth_data import RawL2Snapshot

    loader = DataLoader(data_dir=str(data_dir))
    raw_l2_data_type = DataType(RawL2Snapshot)
    batch_size = max(1, _RAW_L2_ENGINE_BATCH_MS // max(1, int(sample_interval_ms)))

    batch: list = []
    for snapshot in loader.iter_raw_l2(
        date_from, date_to, symbol=symbol, sample_interval_ms=sample_interval_ms
    ):
        batch.append(CustomData(data_type=raw_l2_data_type, data=snapshot))
        if len(batch) >= batch_size:
            yield batch
            batch = []
    if batch:
        yield batch


def add_raw_l2_data_to_engine(
    engine: Any,
    data_dir: str,
    symbol: str,
    date_from: str,
    date_to: str,
    sample_interval_ms: int = 100,
) -> int:
    """Feed `RawL2Snapshot` into a native `BacktestEngine` (Phase 3, raw-L2
    depth feed pilot — mirrors `add_depth_data_to_engine` exactly, mold
    :1625-1710).

    Streams from `iter_raw_l2_engine_batches()` (the bounded generator,
    already ascending by `ts_init`) and calls `engine.add_data(batch,
    sort=False)` once per batch — NEVER `DataLoader.load_raw_l2()`'s
    full-range `list()` materialization (JD round1 CRITICAL 2 fix, see
    `_RAW_L2_ENGINE_BATCH_MS` docstring above for the honest scope of what
    this bounds and what it does not). `BacktestEngine` sorts/interleaves by
    `ts_init` with trades/bars automatically once the caller's own
    `engine.sort_data()` runs (design D4 consequence, same as the bucketed
    feed) — batch order here does not need to match final replay order.

    This function itself is still a WHOLE-RANGE primitive: it never calls
    `engine.run()`/`engine.clear_data()` between batches, so every batch it
    feeds stays resident in the engine until the caller's own end-of-range
    cycle. It remains intentional/correct for non-chunked callers (tests,
    small ad-hoc ranges) — production's day-loop (JD round1 dayloop fix) no
    longer calls this function for heavy raw-L2 backtests; it drives
    `iter_raw_l2_engine_batches()` directly instead, interleaving a
    run()/clear_data() cycle per batch to close the CRITICAL 2 residual at
    the call site that actually owns it. See
    `test_raw_l2_day_scale_load.py::TestListPathEngineFeedRAMBound` for the
    documented scope split between this primitive and the production path.

    `RawL2Snapshot` is wrapped in `CustomData(data_type=..., data=snapshot)`
    for the same reason `BucketedDepthSnapshot` is: it is a custom
    (non-built-in) `Data` subtype, and a raw custom `Data` instance handed
    directly to `engine.add_data(...)` is silently dropped by the
    `DataEngine` dispatcher (confirmed empirically for the bucketed sibling;
    same mechanism applies here).

    Caller is responsible for constructing `engine` and having already added
    trades/bars/bucketed-depth; this only adds the raw-L2 stream. A range
    with no `depth_l2_raw/` parquet is not an error — `iter_raw_l2()`
    degrades every sample to `no_data=True` rather than raising (WU1
    contract) — this function still feeds those `no_data=True` samples
    on to `LayeringActor` (Phase 5), which is the one responsible for
    honoring the no_data/gap distinction and never fabricating a signal
    from a broken book.

    Returns the number of `RawL2Snapshot` instances added.
    """
    from nautilus_trader.model.identifiers import ClientId

    client_id = ClientId("BINANCE")
    total = 0
    for batch in iter_raw_l2_engine_batches(
        data_dir, symbol, date_from, date_to, sample_interval_ms=sample_interval_ms
    ):
        # Same `client_id` rationale as `add_depth_data_to_engine`:
        # `CustomData` has no `instrument_id` of its own, so
        # `BacktestEngine.add_data()` requires an explicit `client_id`
        # matching every production venue add.
        engine.add_data(batch, client_id=client_id, sort=False)
        total += len(batch)
    return total


def feed_raw_l2_for_day_if_active(
    engine: Any,
    raw_l2_active: bool,
    data_dir: str,
    symbol: str,
    day_str: str,
) -> int:
    """Per-day gated raw-L2 feed — the single call site both production run
    loops in `scripts/run_backtest_nautilus.py` invoke (catalog loop and
    non-catalog loop), mirroring `feed_depth_for_day_if_active` exactly so
    the gating predicate and the feed call can never drift apart between the
    two loops, and so the bucketed and raw-L2 feeds share the same call-site
    shape (Phase 3, Task 3.1).

    `raw_l2_active` MUST be pre-computed by the caller as
    `dependency_plan_active and bool(set(plan.actors) & RAW_L2_ACTORS)` —
    i.e. true only when the dependency actor plan is the one actually
    driving actor construction AND that plan contains an actor in `RAW_L2_ACTORS`
    (Layering/Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement, NOT a bucketed depth actor — `RAW_L2_ACTORS` is disjoint
    from `_BUCKETED_DEPTH_ACTORS`, so a dom/wall/stacking/exhaustion-only
    plan never trips this feed, and a layering-only plan never trips the
    bucketed one — spec "Per-day gated feed" / design "feed-routing split").
    This keeps this function a thin, side-effect-free feeder — no
    re-derivation of the gate — while guaranteeing plans without raw-L2 actors
    never call `engine.add_data` for raw L2.

    A no-op (returns 0, never calls `engine.add_data`) when `raw_l2_active`
    is False.
    """
    if not raw_l2_active:
        return 0
    return add_raw_l2_data_to_engine(engine, str(data_dir), symbol, day_str, day_str)


# ── Replay loop ────────────────────────────────────────────────────────────────
#
# NOTE (scope of `run_replay_loop` / `PeriodBoundaryTracker`): this loop and
# the tracker it drives are a TEST-ONLY parity-gate oracle (compat replay,
# used by `test_trade_parity.py`, `test_paper_parity.py`, `_ab_capture_new.py`).
# PRODUCTION backtests (`scripts/run_backtest_nautilus.py`) build bars via
# `catalog_helpers.bars_from_df` + the Nautilus `BacktestEngine`, which
# already materializes the trailing partial bar as part of its own bar
# aggregation — production never goes through this loop or needed the
# `flush_open_bars()` fix at all. The F1 fix (terminal-bar flush) is a
# parity-ORACLE correctness fix, not a production-fidelity change.

def run_replay_loop(
    df_trades: Any,
    actors_with_bar: list,
    actors_tick: list,
    instrument_id: Any,
    strategy: Any,
    verbose: bool = False,
    progress_every: int = 500_000,
    replay_state: Optional[ReplayState] = None,
    finalize: bool = True,
    window_end_ms: Optional[int] = None,
) -> NautilusRunResult:
    """Execute the tick-by-tick replay loop over a pre-loaded aggTrades DataFrame.

    Args:
        df_trades:      pandas DataFrame with columns [timestamp, price, quantity,
                        is_buyer_maker], sorted ascending by timestamp.
        actors_with_bar: ordered actor list for on_bar routing.
        actors_tick:    ordered actor list for on_trade_tick routing.
        instrument_id:  Nautilus InstrumentId for tick/bar construction.
        strategy:       wired YAMLSignalStrategy (last element of both actor lists).
        verbose:        print progress every progress_every rows.
        progress_every: how often to print progress (default 500_000).

    Returns:
        NautilusRunResult with trade_history, signals, final_capital, equity_curve.
    """
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Price, Quantity
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide

    total = len(df_trades)
    if replay_state is None:
        last_price: dict = {"price": 95000.0}
        replay_state = ReplayState(
            last_price=last_price,
            boundary=PeriodBoundaryTracker(actors_with_bar, instrument_id, last_price),
        )

    for i, row in enumerate(df_trades.itertuples(index=False)):
        ts_ms = int(row.timestamp)
        ts_ns = ts_ms * 1_000_000
        price = float(row.price)
        qty   = float(row.quantity)
        is_bm = bool(row.is_buyer_maker)
        aggressor = AggressorSide.SELLER if is_bm else AggressorSide.BUYER

        tick = TradeTick(
            instrument_id=instrument_id,
            price=Price.from_str(f"{price:.2f}"),
            size=Quantity.from_str(f"{qty:.8f}"),
            aggressor_side=aggressor,
            trade_id=TradeId(f"T{replay_state.trade_offset + i}"),
            ts_event=ts_ns,
            ts_init=ts_ns,
        )
        replay_state.last_price["price"] = price

        if not replay_state.initialized:
            replay_state.boundary.initialize(ts_ms)
            replay_state.initialized = True

        closed_tfs = replay_state.boundary.feed(ts_ms, price, qty)
        if closed_tfs:
            replay_state.boundary.emit_bars(closed_tfs, ts_ms)

        for actor in actors_tick:
            actor.on_trade_tick(tick)

        if verbose and i > 0 and i % progress_every == 0:
            registry = strategy._config.registry
            price_r = registry.get("ohlcv_close") or registry.get("ohlcv_4h_close")
            trade_count = (
                len(strategy._sim.trade_history)
                if strategy._sim is not None
                else len(getattr(strategy, "native_trade_history", []))
            )
            print(
                f"[RUNNER] {i:,}/{total:,} | signals={len(strategy.signals)} "
                f"| trades={trade_count} | price={price_r!r}",
                flush=True,
            )

    replay_state.trade_offset += total

    if window_end_ms is not None and replay_state.initialized:
        replay_state.boundary.advance_window(window_end_ms)

    # Force-close any open position only at the end of the full replay.
    if finalize:
        # Terminal-bar flush: emit the final in-progress period's bar for
        # every TF that has one, matching `bars_from_df`'s offline groupby
        # (see `PeriodBoundaryTracker.flush_open_bars()` docstring). Must
        # run BEFORE `on_stop()` so the strategy sees the same final bar
        # close (and any entry it triggers) that the native lane sees via
        # `bars_from_df` + `BacktestEngine`, before positions are
        # force-closed.
        if window_end_ms is None:
            replay_state.boundary.flush_open_bars()
        else:
            replay_state.boundary._flushed = True
        strategy.on_stop()

    # Clear shared klines cache after replay completes.
    from backend_nautilus.data.klines import clear_klines_cache

    clear_klines_cache()

    initial_capital = float(strategy._config.backtest_config.initial_capital)
    return _result_from_strategy(strategy, initial_capital=initial_capital)
