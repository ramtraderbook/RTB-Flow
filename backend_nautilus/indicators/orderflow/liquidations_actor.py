"""LiquidationActor — NautilusTrader Actor for LiquidationCalculator.

Thin glue between NautilusTrader and LiquidationCalculator. Follows the
actor-seam pattern established by SweepActor and other orderflow actors.

Data contract:
  - When no liquidation data is available (default backtest with no Parquet),
    all liq_* keys publish None via get_none_snapshot().
  - When seeded events are loaded via seed_events(), the calculator produces
    computed indicator values published to the registry.

Sim-time compliance:
  - All timestamps come from tick.ts_event (sim-time in backtest, wall-clock in live).
  - No wall-clock calls (time.time(), datetime.now(), time.monotonic()) in actor logic.
  - MissingSimTimeError guard is handled within the calculator (fail-loud).

Publish cadence:
  - get_all_indicators() called from on_trade_tick (throttled at 250ms sim-time).
  - close_period() called from on_bar for 5m/15m/1h closes.

Subscriptions:
  - TradeTick: for throttled get_all_indicators
  - BarType 5m, 15m, 1h: for period close + publish

Published keys (145 flat):
  Cascade (4): liq_cascade_active, liq_cascade_direction, liq_cascade_volume, liq_cascade_count
  Recent (1):  liq_recent_list
  Per-TF (28 × 5 TFs = 140): liq_long_volume_{tf}, liq_short_volume_{tf}, ...
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarSpecification, BarType, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.orderflow.liquidations import LiquidationCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# Publish throttle in sim-time ms (mirrors master TRADE_PUBLISH_THROTTLE_S=0.25)
_LIQ_PUBLISH_THROTTLE_MS: int = 250

# Bar-close TFs for period closure
_BAR_TFS = ("5m", "15m", "1h")

_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m":  (5,  BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h":  (1,  BarAggregation.HOUR),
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
# LiquidationActor
# ---------------------------------------------------------------------------


class LiquidationActor(Actor):
    """Thin glue between NautilusTrader and LiquidationCalculator.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup
    seeding from klines. Tick-driven publish with 250ms sim-time throttle.

    Absent-data contract:
      - When no liquidation events are loaded (no Parquet, no seed_events call),
        the actor publishes None for all 145 liq_* keys.
      - After seed_events() is called with forceOrder data, the calculator
        produces computed indicator values.

    Sim-time compliance:
      - All timestamps from tick.ts_event (sim-time in backtest).
      - No wall-clock calls in actor logic.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        data_dir: str | Path = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/data",
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)

        self._calc = LiquidationCalculator()
        self._has_data: bool = False
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}

        # Throttle state — last sim-time ms when we published to registry
        self._last_publish_ts_ms: int = -_LIQ_PUBLISH_THROTTLE_MS

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        for tf in _BAR_TFS:
            self._bar_types[tf] = _make_bar_type_agg(self._instrument_id, tf)

        self.subscribe_trade_ticks(self._instrument_id)

        for tf, bar_type in self._bar_types.items():
            self.subscribe_bars(bar_type)

        # Publish None immediately when no data is loaded
        if not self._has_data:
            self._publish_none()

    # ------------------------------------------------------------------
    # Data seeding
    # ------------------------------------------------------------------

    def seed_events(self, events: list[dict[str, Any]]) -> None:
        """Seed liquidation events into the calculator (from Parquet or live injection).

        Args:
            events: List of forceOrder dicts with keys: timestamp (ms), price,
                    quantity, side (BUY/SELL).
        """
        if not events:
            self._has_data = False
            self._publish_none()
            return

        for ev in events:
            self._calc.add_liquidation(ev)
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
            # No liquidation data — None values already published, nothing to update
            return

        # Throttled publish at 250ms sim-time
        if sim_ts_ms - self._last_publish_ts_ms >= _LIQ_PUBLISH_THROTTLE_MS:
            self._last_publish_ts_ms = sim_ts_ms
            indicators = self._calc.get_all_indicators()
            for key, val in indicators.items():
                self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        if not self._has_data:
            return

        # Close period with bar OHLC data
        sim_ts_ms = bar.ts_event // 1_000_000
        kline_data = {
            "open": float(bar.open),
            "close": float(bar.close),
            "vwap": float(bar.close),  # approximate; full OHLC not available from Bar
        }
        self._calc.close_period(tf, kline_data)

        # Publish updated state at bar close
        indicators = self._calc.get_all_indicators()
        for key, val in indicators.items():
            self._registry.set(key, val)

        self._last_publish_ts_ms = sim_ts_ms

    # ------------------------------------------------------------------
    # Public API for external callers (tests, engine runner)
    # ------------------------------------------------------------------

    def _publish_none(self) -> None:
        """Publish None for all liq_* keys — absent-data contract."""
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
