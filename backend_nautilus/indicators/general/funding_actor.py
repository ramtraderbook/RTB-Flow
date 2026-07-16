"""FundingActor — NautilusTrader Actor for FundingCalculator.

Thin glue between NautilusTrader and FundingCalculator. Follows the
actor-seam pattern established by LiquidationActor and OITrackerActor.

Data contract:
  - When no funding mark data is available (default backtest, no Parquet),
    all funding_* keys publish None via get_none_snapshot().
  - When seeded mark events are loaded via seed_mark_events(), the calculator
    produces computed indicator values published to the registry.

Sim-time compliance:
  - All timestamps come from event timestamps (sim-time in backtest,
    wall-clock in live injection at the actor boundary).
  - Zero wall-clock calls in actor logic.

Publish cadence:
  - Funding data changes slowly (every 8h settlement). The actor publishes
    on bar close (1h cadence) for efficient YAML re-evaluation without
    flooding the registry per tick.
  - Tick-driven throttled publish at 500ms sim-time for consistency with
    other actors.

Subscriptions:
  - TradeTick: for throttled snapshot publication
  - BarType 1h: for period-based publication

Published keys (10 flat):
  funding_rate_current, funding_rate_annualized, next_funding_time,
  next_funding_countdown_s, funding_direction, funding_trend,
  funding_hours_in_zone, funding_prev_settlement, funding_avg_recent,
  funding_history

Open question (from design):
  - Exact recorded directory conventions for funding history not yet confirmed.
    Until confirmed, the actor operates in absent-data mode (all keys None).
    seed_mark_events() provides the injection seam for future file-based or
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

from backend_nautilus.indicators.general.funding import FundingCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# Publish throttle in sim-time ms
_FUNDING_PUBLISH_THROTTLE_MS: int = 500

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
# FundingActor
# ---------------------------------------------------------------------------


class FundingActor(Actor):
    """Thin glue between NautilusTrader and FundingCalculator.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup
    seeding from klines. Tick-driven publish with 500ms sim-time throttle.

    Absent-data contract:
      - When no mark events are loaded (no Parquet, no seed_mark_events call),
        the actor publishes None for all 10 funding_* keys.
      - After seed_mark_events() is called with markPrice/funding data, the
        calculator produces computed indicator values.

    Open: funding history directory convention not confirmed. The actor
    defaults to absent-data mode (all keys None). seed_mark_events() is
    the injection seam for file-based/live adapters when confirmed.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths): derivado de la raiz del repo (no
        # hardcodeado al clon de un desarrollador especifico) — general ->
        # indicators -> backend_nautilus -> repo. Siempre sobreescrito por
        # los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)

        self._calc = FundingCalculator()
        self._has_data: bool = False
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}

        # Throttle state — last sim-time ms when we published to registry
        self._last_publish_ts_ms: int = -_FUNDING_PUBLISH_THROTTLE_MS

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
            # D1 (cribado-r2-sibling-paths): one-shot INFO — on_start() runs
            # exactly once per build/session, so this is inherently one-shot
            # (never per-bar spam). Lets an operator SEE why every funding_*
            # key degrades to None instead of silently wondering.
            logger.info(
                "FundingActor: no funding reference table loaded — all "
                "funding_* keys will degrade to None for this run (see "
                "seed_mark_events)."
            )
            self._publish_none()

    # ------------------------------------------------------------------
    # Data seeding
    # ------------------------------------------------------------------

    def seed_mark_events(self, events: list[dict[str, Any]]) -> None:
        """Seed funding/markPrice events into the calculator.

        Args:
            events: List of markPrice dicts with keys: timestamp (ms),
                    funding_rate (float), next_funding_time (int).
        """
        if not events:
            self._has_data = False
            self._publish_none()
            return

        for ev in events:
            self._calc.update(ev)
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
            # No funding data — None values already published, nothing to update
            return

        # Throttled publish at 500ms sim-time
        if sim_ts_ms - self._last_publish_ts_ms >= _FUNDING_PUBLISH_THROTTLE_MS:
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
        """Publish None for all funding_* keys — absent-data contract."""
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
