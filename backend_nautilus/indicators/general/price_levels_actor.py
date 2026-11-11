"""PriceLevelsActor — NautilusTrader Actor for PriceLevelTracker (NO wall-clock, fidelity critical).

Wall-clock discipline:
- price_levels.py raises MissingSimTimeError (fail-loud) on absent sim-time in update()
  and initialize_from_klines() — the wall-clock fallback was removed. The Actor always passes
  ts_ms > 0 to update(), and initialize_from_klines() uses klines[-1]['timestamp'] which is
  always set by aggregate_klines_1d output (invariant: day_key * 86_400_000 > 0).

Subscriptions:
- TradeTick: update() + throttled get_breakout_indicators() publish (250ms sim-time)
- BarType 5m: on_bar_close for daily/weekly periods (BREAKOUT_CONFIRM_TF)
- BarType 15m: on_bar_close for monthly period
- BarType 1h: on_bar_close for quarterly/semiannual/annual periods
  (4h/1D NOT subscribed — not needed for confirmation)

Klines seed (I-8, I-E: quarterly/daily NOT seeded):
- aggregate_klines_1d() in on_start() with replay_start_ms.
- annual: klines[-365:]
- semiannual: klines[-180:]
- monthly: klines[-30:]
- weekly: klines[-7:]
- quarterly: NOT seeded (master parity)
- daily: NOT seeded (master parity)

Published keys (≈80):
From update(): ~33 flat keys (price_high_*, price_low_*, price_range_*, price_prev_high_*,
    price_prev_low_*, price_position_*_pct)
From get_breakout_indicators(): ~48 flat keys (price_high_*_tap, price_low_*_tap,
    price_high_*_breakout, price_low_*_breakout, price_high_*_breakout_false, price_low_*_breakout_false)
From on_bar_close(): emits confirmed breakout keys transiently (merged into registry)
"""
from __future__ import annotations

import logging
from pathlib import Path

from nautilus_trader.common.actor import Actor
from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick, DataType
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.klines_1d import aggregate_klines_1d
from backend_nautilus.indicators.general.price_levels import PERIODS, PriceLevelTracker
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# Matching master module.py TRADE_PUBLISH_THROTTLE_S = 0.25
PRICE_LEVELS_PUBLISH_THROTTLE_MS: int = 250

# Confirmation TF → BarType subscription (master BREAKOUT_CONFIRM_TF)
# daily/weekly → 5m, monthly → 15m, quarterly/semiannual/annual → 1h
_CONFIRM_BAR_TFS = ("5m", "15m", "1h")

# Issue #269: the previous calendar year can start up to ~731 days before the
# replay day; 800 closed days always cover it (fewer days -> "unavailable").
_SEED_MAX_DAYS = 800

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
# PriceLevelsSnapshot
# ---------------------------------------------------------------------------

class PriceLevelsSnapshot(NautilusData):
    """Snapshot of PriceLevelTracker state at bar close."""

    def __new__(
        cls,
        instrument_id: str,
        ts_event: int,
        ts_init: int,
        indicators: dict,
        tf: str,
    ) -> "PriceLevelsSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.indicators = indicators
        instance.tf = tf
        return instance

    def __repr__(self) -> str:
        return f"PriceLevelsSnapshot(tf={self.tf}, ts_event={self.ts_event})"


# ---------------------------------------------------------------------------
# PriceLevelsActor
# ---------------------------------------------------------------------------

class PriceLevelsActor(Actor):
    """Thin glue between NautilusTrader and PriceLevelTracker.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup,
    no daily reset (period resets are internal to PriceLevelTracker via date comparison).

    Wall-clock discipline:
    - Always passes ts_ms > 0 via update() → datetime.now() fallbacks dead.
    - initialize_from_klines() uses klines[-1]['timestamp'] from aggregate_klines_1d output.

    Klines seed (I-8, I-E):
    - aggregate_klines_1d() on_start() with replay_start_ms.
    - Seeded: all periods, calendar boundaries, previous period only when complete (#269).
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths): derivado de la raiz del repo (no
        # hardcodeado al clon de un desarrollador especifico) — general ->
        # indicators -> backend_nautilus -> repo. Siempre sobreescrito por
        # los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        replay_start_ms: int = 0,
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._replay_start_ms = replay_start_ms

        self._calc = PriceLevelTracker()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}

        # Throttle state — last sim-time ms when we published breakout indicators
        self._last_publish_ts_ms: int = -PRICE_LEVELS_PUBLISH_THROTTLE_MS

    # ------------------------------------------------------------------
    # Seed (called in on_start)
    # ------------------------------------------------------------------

    def _seed_from_klines(self) -> None:
        """Seed PriceLevelTracker from 1D klines (I-8, I-E).

        Issue #269: every period (daily..annual) is seeded with CALENDAR
        boundaries from closed days only (aggregate_klines_1d excludes the
        incomplete day, I-8): current period so far + the full previous period,
        or "unavailable" when the previous period is not fully covered. Enough
        history is loaded to cover the previous calendar year.
        """
        if self._replay_start_ms <= 0:
            return
        klines_1d = aggregate_klines_1d(self._data_dir, self._replay_start_ms, max_days=_SEED_MAX_DAYS)
        if not klines_1d:
            return

        self._calc.seed_from_daily_klines(klines_1d)
        logger.info("PriceLevelsActor: seeded %d periods from %d 1D klines", len(PERIODS), len(klines_1d))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        for tf in _CONFIRM_BAR_TFS:
            self._bar_types[tf] = _make_bar_type_agg(self._instrument_id, tf)

        # Seed before subscribing
        self._seed_from_klines()

        self.subscribe_trade_ticks(self._instrument_id)
        for tf, bar_type in self._bar_types.items():
            self.subscribe_bars(bar_type)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        sim_ts_ms = tick.ts_event // 1_000_000   # ns → ms

        price = float(tick.price)

        # update() returns base H/L/range/position indicators
        price_data = self._calc.update(price, float(sim_ts_ms))
        for key, val in price_data.items():
            self._registry.set(key, val)

        # Throttled publish of breakout indicators at 250ms sim-time
        if sim_ts_ms - self._last_publish_ts_ms >= PRICE_LEVELS_PUBLISH_THROTTLE_MS:
            self._last_publish_ts_ms = sim_ts_ms
            breakout_data = self._calc.get_breakout_indicators(float(sim_ts_ms))
            for key, val in breakout_data.items():
                self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Bar handler — confirmation TFs only
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        sim_ts_ms = bar.ts_event // 1_000_000

        # on_bar_close returns confirmed breakout indicators for this TF
        breakout_result = self._calc.on_bar_close(
            timeframe=tf,
            close_price=float(bar.close),
            high_price=float(bar.high),
            low_price=float(bar.low),
            ts_ms=float(sim_ts_ms),
        )
        for key, val in breakout_result.items():
            self._registry.set(key, val)

        # Also publish full breakout indicator set after bar close
        all_breakout = self._calc.get_breakout_indicators(float(sim_ts_ms))
        for key, val in all_breakout.items():
            self._registry.set(key, val)

        self._last_publish_ts_ms = sim_ts_ms

        snapshot = PriceLevelsSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            indicators={**breakout_result, **all_breakout},
            tf=tf,
        )
        data_type = DataType(PriceLevelsSnapshot, metadata={"tf": tf})
        self.publish_data(data_type, snapshot)
