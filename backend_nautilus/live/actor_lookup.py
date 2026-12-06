"""Resolve live actors by canonical native-engine slot, not class names."""
import sys

from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor
from backend_nautilus.indicators.general.funding_actor import FundingActor
from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
from backend_nautilus.indicators.general.net_positions_actor import NetPositionsActor
from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsActor
from backend_nautilus.indicators.general.volume_profile_actor import VolumeProfileActor
from backend_nautilus.indicators.general.vwap_actor import VWAPActor
from backend_nautilus.indicators.general.vwap_multiperiod_actor import VwapMultiperiodActor
from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor
from backend_nautilus.indicators.orderflow.aggressive_actor import AggressiveOrderTrackerActor
from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import AggTradeOrderFlowExtrasActor
from backend_nautilus.indicators.orderflow.changepoint_actor import ChangepointActor
from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
from backend_nautilus.indicators.orderflow.flow_confluence_actor import FlowConfluenceActor
from backend_nautilus.indicators.orderflow.flow_ema_actor import FlowEmaActor
from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor
from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor
from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor
from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
from backend_nautilus.indicators.orderflow.sweep_actor import SweepActor
from backend_nautilus.indicators.orderflow.trade_velocity_actor import TradeVelocityActor
from backend_nautilus.indicators.orderflow.trapped_actor import TrappedActor
from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor

_PYTHON_ACTORS = {
    "layering": LayeringActor,
    "bar_stats": BarStatsActor,
    "funding": FundingActor,
    "general_accumulators": GeneralAccumulatorsActor,
    "net_positions": NetPositionsActor,
    "ohlcv": OHLCVActor,
    "oi_tracker": OITrackerActor,
    "price_levels": PriceLevelsActor,
    "volume_profile": VolumeProfileActor,
    "vwap": VWAPActor,
    "vwap_multiperiod": VwapMultiperiodActor,
    "absorption": AbsorptionActor,
    "aggressive": AggressiveOrderTrackerActor,
    "extras": AggTradeOrderFlowExtrasActor,
    "changepoint": ChangepointActor,
    "cvd": CVDActor,
    "delta": DeltaActor,
    "flow_confluence": FlowConfluenceActor,
    "flow_ema": FlowEmaActor,
    "footprint": FootprintActor,
    "imbalance": ImbalanceActor,
    "level_rejection": LevelRejectionActor,
    "liquidation": LiquidationActor,
    "oi_signals": OISignalsActor,
    "sweep": SweepActor,
    "velocity": TradeVelocityActor,
    "trapped": TrappedActor,
    "technical": TechnicalIndicatorsActor,
}


def find_actor(actors, slot):
    """Return the first actor owning slot, including native hosts and subclasses."""
    actor_type = _PYTHON_ACTORS.get(slot)
    # An existing native host implies its module is already loaded. Never import it
    # here: the Python-only rollback must not depend on the native artifact.
    native_module = sys.modules.get("backend_nautilus.indicators.native_engine_actor")
    native_type = getattr(native_module, "NativeEngineActor", None)
    for actor in actors:
        # NativeEngineActor subclasses OHLCVActor regardless of its hosted slot.
        if native_type is not None and isinstance(actor, native_type):
            if actor._native_slot == slot:
                return actor
        elif actor_type is not None and isinstance(actor, actor_type):
            return actor
    return None
