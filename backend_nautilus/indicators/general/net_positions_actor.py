"""NetPositionsActor — NautilusTrader Actor for NetPositionsCalculator.

Thin glue between NautilusTrader and NetPositionsCalculator. Follows the
actor-seam pattern established by FundingActor and LiquidationActor.

Data contract:
  - When no net position REST data is available (default backtest, no history),
    all net_* keys publish None via get_none_snapshot().
  - When seeded events are loaded via seed_events(), the calculator
    produces computed indicator values published to the registry.

Sim-time compliance:
  - All timestamps come from event timestamps (sim-time in backtest,
    wall-clock in live injection at the actor boundary).
  - Zero wall-clock calls in actor logic.

Publish cadence:
  - Net positions change slowly (REST polling every 5 min). The actor publishes
    on bar close (1h cadence) for efficient YAML re-evaluation.
  - Tick-driven throttled publish at 500ms sim-time for consistency.

Subscriptions:
  - TradeTick: for throttled snapshot publication
  - BarType 1h: for period-based publication

Published keys (8 flat):
  net_ls_ratio, net_long_pct, net_short_pct, net_trend_1h, net_trend_4h,
  net_percentile_7d, net_divergence, timestamp

Open question (from design):
  - Exact recorded directory conventions for net-position history not yet confirmed.
    Until confirmed, the actor operates in absent-data mode (all keys None).
    seed_events() provides the injection seam for future file-based or
    live feed adapters.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarSpecification, BarType, TradeTick
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.general.net_positions import NetPositionsCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# Publish throttle in sim-time ms
_NET_PUBLISH_THROTTLE_MS: int = 500

# Bar-close TFs for period publication
_BAR_TFS = ("1h",)

_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "1h": (1, BarAggregation.HOUR),
}


def _make_bar_type_agg(instrument_id: InstrumentId, tf: str) -> BarType:
    step, agg = _BAR_SPEC[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    return BarType(instrument_id, spec)


def _bar_type_to_tf(bar_type: BarType) -> str | None:
    spec = bar_type.spec
    for tf, (step, agg) in _BAR_SPEC.items():
        if spec.step == step and spec.aggregation == agg:
            return tf
    return None


# ---------------------------------------------------------------------------
# NetPositionsActor
# ---------------------------------------------------------------------------


class NetPositionsActor(Actor):
    """Thin glue between NautilusTrader and NetPositionsCalculator.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup
    seeding from klines. Tick-driven publish with 500ms sim-time throttle.

    Absent-data contract:
      - When no net position events are loaded (no REST history, no
        seed_events call), the actor publishes None for all 8 net_* keys.
      - After seed_events() is called with topLongShortPositionRatio data,
        the calculator produces computed indicator values.

    Open: net-position history directory convention not confirmed. The actor
    defaults to absent-data mode (all keys None). seed_events() is
    the injection seam for file-based/live adapters when confirmed.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        data_dir: str | Path = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/data",
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)

        self._calc = NetPositionsCalculator()
        self._has_data: bool = False
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}

        # Throttle state — last sim-time ms when we published to registry
        self._last_publish_ts_ms: int = -_NET_PUBLISH_THROTTLE_MS

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        for tf in _BAR_TFS:
            self._bar_types[tf] = _make_bar_type_agg(self._instrument_id, tf)

        self.subscribe_trade_ticks(self._instrument_id)

        for tf, bar_type in self._bar_types.items():
            self.subscribe_bars(bar_type)

        # Publish None immediately when no data is loaded — absent-data contract
        if not self._has_data:
            self._publish_none()

    # ------------------------------------------------------------------
    # Data seeding
    # ------------------------------------------------------------------

    def seed_events(self, events: list[dict[str, Any]]) -> None:
        """Seed net position events into the calculator.

        Args:
            events: List of topLongShortPositionRatio dicts with keys:
                    timestamp (ms), longAccount, shortAccount,
                    longShortRatio, price.
        """
        if not events:
            self._has_data = False
            self._publish_none()
            return

        for ev in events:
            self._calc.feed(ev)
        self._has_data = True

        # Publish the current state after seeding
        indicators = self._calc.get_all_indicators()
        for key, val in indicators.items():
            self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Sim-time injection
        sim_ts_ms = tick.ts_event // 1_000_000

        if not self._has_data:
            # No net position data — None values already published, nothing to update
            return

        # Throttled publish at 500ms sim-time
        if sim_ts_ms - self._last_publish_ts_ms >= _NET_PUBLISH_THROTTLE_MS:
            self._last_publish_ts_ms = sim_ts_ms
            indicators = self._calc.get_all_indicators()
            for key, val in indicators.items():
                self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Bar handler — publish on 1h bar close
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        if not self._has_data:
            return

        sim_ts_ms = bar.ts_event // 1_000_000
        indicators = self._calc.get_all_indicators()
        for key, val in indicators.items():
            self._registry.set(key, val)
        self._last_publish_ts_ms = sim_ts_ms

    # ------------------------------------------------------------------
    # Public API for external callers (tests, engine runner)
    # ------------------------------------------------------------------

    def _publish_none(self) -> None:
        """Publish None for all net_* keys — absent-data contract."""
        none_snap = self._calc.get_none_snapshot()
        for key, val in none_snap.items():
            self._registry.set(key, val)

    def _get_current_indicators(self) -> dict[str, Any]:
        """Return current indicator snapshot from calculator.

        When no data is loaded, returns None snapshot.
        """
        if not self._has_data:
            return self._calc.get_none_snapshot()
        return self._calc.get_all_indicators()
