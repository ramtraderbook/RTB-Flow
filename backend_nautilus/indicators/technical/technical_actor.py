"""TechnicalIndicatorsActor — Módulo 3.3.

Exposes NautilusTrader built-in technical indicators as RegistryAdapter keys,
making them available in YAML strategies and the LLM Generator catalog.

Design principles:
- One actor, all indicators. No one-actor-per-indicator overhead.
- Bar-based update: all indicators update on on_bar() (bar close).
  No intermediate tick-based updates (these are close-price / OHLC indicators).
- Published on every bar close. No throttle needed (closes are infrequent).
- Fidelity: sim-time comes from bar.ts_event (ns). No wall-clock usage.
- NO kline seeding: indicators initialize naturally after period bars close.
  This means 5m indicators initialized after 14-200 × 5m bars (1.1-16.6h of replay).
  Acceptable for backtests starting with a warmup period.

Indicators per timeframe:
  Volatility:
    atr_{tf}                  — AverageTrueRange(14)
    bb_{tf}_upper             — BollingerBands(20, 2.0) upper
    bb_{tf}_middle            — BollingerBands(20, 2.0) middle (SMA of typical price)
    bb_{tf}_lower             — BollingerBands(20, 2.0) lower
    bb_{tf}_width             — (upper - lower) / middle (normalized width)
    donchian_{tf}_upper       — DonchianChannel(20) upper
    donchian_{tf}_middle      — DonchianChannel(20) middle
    donchian_{tf}_lower       — DonchianChannel(20) lower
    keltner_{tf}_upper        — KeltnerChannel(20, 2.0) upper
    keltner_{tf}_middle       — KeltnerChannel(20, 2.0) middle (EMA)
    keltner_{tf}_lower        — KeltnerChannel(20, 2.0) lower

  Momentum:
    rsi_{tf}                  — RelativeStrengthIndex(14)
    stoch_{tf}_k              — Stochastics(14, 3) %K
    stoch_{tf}_d              — Stochastics(14, 3) %D
    roc_{tf}                  — RateOfChange(14)
    macd_{tf}                 — MACD line: EMA12 - EMA26 (value only; no separate signal/hist)

  Trend / Moving Averages:
    ema_{tf}_20               — ExponentialMovingAverage(20)
    ema_{tf}_50               — ExponentialMovingAverage(50)
    ema_{tf}_200              — ExponentialMovingAverage(200)
    sma_{tf}_50               — SimpleMovingAverage(50)
    wma_{tf}_20               — WeightedMovingAverage(20)
    dmi_plus_{tf}             — DirectionalMovement(14) positive DI
    dmi_minus_{tf}            — DirectionalMovement(14) negative DI

Total: 23 keys × 5 TFs = 115 registry entries.

Notes:
  - MACD exposes only the MACD line (fast EMA - slow EMA). NautilusTrader's
    MovingAverageConvergenceDivergence does not expose a separate signal line or
    histogram — only the difference. Naming reflects this: macd_{tf} (not macd_{tf}_line).
  - Bollinger Bands are computed on the typical price (high + low + close) / 3 with a
    population standard deviation; the middle band is an SMA of the typical price (NOT an EMA).
  - dmi_plus_{tf} / dmi_minus_{tf} are canonical DI% oscillators in [0, 100]:
    100 * Wilder-smoothed(±DM) / ATR, using the same-period Wilder ATR(14). They are
    published only when the Wilder ATR is initialized and strictly positive (guards the
    division; skipped/None otherwise). ADX is not available as a built-in (follow-up).
  - bb_{tf}_width = (upper - lower) / middle when middle > 0, else 0.0.
  - All keys are published only when the indicator is initialized (initialized == True).
    Before initialization, keys are absent (RegistryAdapter.get returns None); they are
    never published as 0.0.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from nautilus_trader.indicators.volatility import (
    AverageTrueRange,
    BollingerBands,
    DonchianChannel,
    KeltnerChannel,
)
from nautilus_trader.indicators.momentum import (
    RelativeStrengthIndex,
    Stochastics,
    RateOfChange,
)
from nautilus_trader.indicators.trend import (
    MovingAverageConvergenceDivergence,
    DirectionalMovement,
)
from nautilus_trader.indicators.averages import (
    ExponentialMovingAverage,
    MovingAverageType,
    SimpleMovingAverage,
    WeightedMovingAverage,
)

from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# Max WARNING lines emitted per (indicator, tf) before failures are throttled.
_MAX_WARNINGS_PER_INDICATOR = 3

_TF_TO_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m":  (5,  BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h":  (1,  BarAggregation.HOUR),
    "4h":  (4,  BarAggregation.HOUR),
    "1D":  (1,  BarAggregation.DAY),
}

ALL_TFS = ("5m", "15m", "1h", "4h", "1D")


@dataclass
class _TFIndicators:
    """All technical indicators for one timeframe."""
    tf: str

    # Volatility
    # Wilder RMA for ATR (classic/TradingView ATR); default SIMPLE would be an SMA-of-TR.
    atr: AverageTrueRange = field(
        default_factory=lambda: AverageTrueRange(14, ma_type=MovingAverageType.WILDER)
    )
    bb: BollingerBands = field(default_factory=lambda: BollingerBands(20, 2.0))
    donchian: DonchianChannel = field(default_factory=lambda: DonchianChannel(20))
    # Middle band stays EMA (default); internal ATR uses Wilder (classic Keltner).
    keltner: KeltnerChannel = field(
        default_factory=lambda: KeltnerChannel(20, 2.0, ma_type_atr=MovingAverageType.WILDER)
    )

    # Momentum
    # Wilder smoothing for RSI (classic/TradingView RSI); default EXPONENTIAL differs ~7pt.
    rsi: RelativeStrengthIndex = field(
        default_factory=lambda: RelativeStrengthIndex(14, ma_type=MovingAverageType.WILDER)
    )
    stoch: Stochastics = field(default_factory=lambda: Stochastics(14, 3))
    roc: RateOfChange = field(default_factory=lambda: RateOfChange(14))
    macd: MovingAverageConvergenceDivergence = field(
        default_factory=lambda: MovingAverageConvergenceDivergence(12, 26)
    )

    # Trend / MAs
    ema_20: ExponentialMovingAverage = field(default_factory=lambda: ExponentialMovingAverage(20))
    ema_50: ExponentialMovingAverage = field(default_factory=lambda: ExponentialMovingAverage(50))
    ema_200: ExponentialMovingAverage = field(default_factory=lambda: ExponentialMovingAverage(200))
    sma_50: SimpleMovingAverage = field(default_factory=lambda: SimpleMovingAverage(50))
    # Explicit linearly-increasing weights (oldest..newest) so the newest bar carries the
    # most weight -> a real WMA. weights=None would make Nautilus compute an unweighted mean (SMA).
    wma_20: WeightedMovingAverage = field(
        default_factory=lambda: WeightedMovingAverage(
            20, weights=[float(i) for i in range(1, 21)]
        )
    )
    # Wilder-smoothed +DM/-DM; published as canonical DI% via ATR normalization (see _publish).
    dmi: DirectionalMovement = field(
        default_factory=lambda: DirectionalMovement(14, ma_type=MovingAverageType.WILDER)
    )


class TechnicalIndicatorsActor(Actor):
    """NautilusTrader Actor for Módulo 3.3 — built-in technical indicators.

    Subscribes to Bar closes for all 5 timeframes. On each bar close,
    updates the relevant indicators and publishes 23 keys per TF to
    the shared RegistryAdapter.

    No klines seed: indicators warm up naturally during replay.
    No wall-clock usage: sim-time comes exclusively from bar.ts_event.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
    ) -> None:
        super().__init__()
        self._registry = registry
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)

        # One set of indicators per TF
        self._inds: dict[str, _TFIndicators] = {
            tf: _TFIndicators(tf=tf) for tf in ALL_TFS
        }

        # BarType → TF string (built in on_start)
        self._bar_type_map: dict[str, str] = {}  # bar_type str repr → tf

        # Rate-limited failure visibility: count warnings emitted per
        # (indicator_class, tf) so a genuinely-raising indicator surfaces at
        # WARNING (not a silent DEBUG freeze) without spamming the log on every
        # bar. First _MAX_WARNINGS_PER_INDICATOR are logged; after that a single
        # suppression notice is emitted and further failures stay silent.
        self._warn_counts: dict[tuple[str, str], int] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
            spec = BarSpecification(step, agg, PriceType.LAST)
            bar_type = BarType(self._instrument_id, spec)
            self._bar_type_map[str(bar_type)] = tf
            self.subscribe_bars(bar_type)
        logger.info("TechnicalIndicatorsActor: started, subscribed to %d bar types", len(_TF_TO_BAR_SPEC))

    # ------------------------------------------------------------------
    # Bar handler — core update path
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = self._bar_type_map.get(str(bar.bar_type))
        if tf is None:
            return

        ind = self._inds[tf]
        self._update_indicators(ind, bar)
        self._publish(ind, tf)

    # ------------------------------------------------------------------
    # Internal: update indicators for one TF
    # ------------------------------------------------------------------

    def _warn_indicator_failure(self, indicator_name: str, tf: str, exc: Exception) -> None:
        """Rate-limited WARNING for a raising indicator.

        A raising indicator does NOT kill the update loop (the caller still
        `continue`s so the other indicators for this TF update) — but the
        failure MUST be visible, otherwise the indicator silently FREEZES at
        its last published value and keeps re-publishing it (same class as the
        3.0 VWAP freeze). We warn the first `_MAX_WARNINGS_PER_INDICATOR`
        occurrences per (indicator, tf), then emit a single suppression notice
        so a real failure surfaces without flooding the log on every bar.
        """
        counter_key = (indicator_name, tf)
        count = self._warn_counts.get(counter_key, 0) + 1
        self._warn_counts[counter_key] = count
        if count <= _MAX_WARNINGS_PER_INDICATOR:
            logger.warning(
                "TechnicalIndicatorsActor: %s update failed for %s: %s "
                "(value FROZEN at last publish until it recovers)",
                indicator_name, tf, exc,
            )
            if count == _MAX_WARNINGS_PER_INDICATOR:
                logger.warning(
                    "TechnicalIndicatorsActor: %s for %s failed %d times; "
                    "throttling further warnings for this indicator.",
                    indicator_name, tf, count,
                )

    def _reset_indicator_failure(self, indicator_name: str, tf: str) -> None:
        """Clear the per-(indicator, tf) warning budget after a successful update.

        Without this, `_warn_counts` is monotonic: once an indicator exhausts
        `_MAX_WARNINGS_PER_INDICATOR` its failures are silent FOREVER, even a
        much-later new burst. Resetting on success keeps the rate-limit (a
        healthy indicator never warns) while restoring visibility for a fresh
        failure episode.
        """
        if self._warn_counts.get((indicator_name, tf)):
            self._warn_counts.pop((indicator_name, tf), None)

    def _update_indicators(self, ind: _TFIndicators, bar: Bar) -> None:
        """Feed one closed bar to all indicators for this TF."""
        # All handle_bar-capable indicators
        for indicator in (
            ind.atr,
            ind.bb,
            ind.donchian,
            ind.keltner,
            ind.rsi,
            ind.stoch,
            ind.roc,
            ind.ema_20,
            ind.ema_50,
            ind.ema_200,
            ind.sma_50,
            ind.wma_20,
            ind.dmi,
        ):
            try:
                indicator.handle_bar(bar)
            except Exception as exc:
                # continue is preserved (one bad indicator must not kill the
                # others), but the failure is now visible at WARNING.
                self._warn_indicator_failure(type(indicator).__name__, ind.tf, exc)
            else:
                # A successful update clears the throttle budget so a LATER
                # transient burst warns again instead of staying silent forever.
                self._reset_indicator_failure(type(indicator).__name__, ind.tf)

        # MACD: uses update_raw(close) — handle_bar is buggy in this build
        macd_name = type(ind.macd).__name__ + ".update_raw"
        try:
            ind.macd.update_raw(bar.close.as_double())
        except Exception as exc:
            self._warn_indicator_failure(macd_name, ind.tf, exc)
        else:
            self._reset_indicator_failure(macd_name, ind.tf)

    # ------------------------------------------------------------------
    # Internal: publish keys to registry
    # ------------------------------------------------------------------

    def _publish(self, ind: _TFIndicators, tf: str) -> None:
        """Write all 23 indicator keys for this TF to the registry."""
        reg = self._registry

        # ATR
        if ind.atr.initialized:
            reg.set(f"atr_{tf}", ind.atr.value)

        # Bollinger Bands
        if ind.bb.initialized:
            upper = float(ind.bb.upper)
            middle = float(ind.bb.middle)
            lower = float(ind.bb.lower)
            reg.set(f"bb_{tf}_upper", upper)
            reg.set(f"bb_{tf}_middle", middle)
            reg.set(f"bb_{tf}_lower", lower)
            width = (upper - lower) / middle if middle > 0 else 0.0
            reg.set(f"bb_{tf}_width", width)

        # Donchian Channel
        if ind.donchian.initialized:
            reg.set(f"donchian_{tf}_upper", float(ind.donchian.upper))
            reg.set(f"donchian_{tf}_middle", float(ind.donchian.middle))
            reg.set(f"donchian_{tf}_lower", float(ind.donchian.lower))

        # Keltner Channel
        if ind.keltner.initialized:
            reg.set(f"keltner_{tf}_upper", float(ind.keltner.upper))
            reg.set(f"keltner_{tf}_middle", float(ind.keltner.middle))
            reg.set(f"keltner_{tf}_lower", float(ind.keltner.lower))

        # RSI — Nautilus returns [0, 1]; scale to [0, 100] for YAML compatibility
        if ind.rsi.initialized:
            reg.set(f"rsi_{tf}", float(ind.rsi.value) * 100.0)

        # Stochastics
        if ind.stoch.initialized:
            reg.set(f"stoch_{tf}_k", float(ind.stoch.value_k))
            reg.set(f"stoch_{tf}_d", float(ind.stoch.value_d))

        # Rate of Change
        if ind.roc.initialized:
            reg.set(f"roc_{tf}", float(ind.roc.value))

        # MACD line
        if ind.macd.initialized:
            reg.set(f"macd_{tf}", float(ind.macd.value))

        # EMAs
        if ind.ema_20.initialized:
            reg.set(f"ema_{tf}_20", float(ind.ema_20.value))
        if ind.ema_50.initialized:
            reg.set(f"ema_{tf}_50", float(ind.ema_50.value))
        if ind.ema_200.initialized:
            reg.set(f"ema_{tf}_200", float(ind.ema_200.value))

        # SMA
        if ind.sma_50.initialized:
            reg.set(f"sma_{tf}_50", float(ind.sma_50.value))

        # WMA
        if ind.wma_20.initialized:
            reg.set(f"wma_{tf}_20", float(ind.wma_20.value))

        # DMI — canonical DI% = 100 * Wilder-smoothed(±DM) / ATR (same-period Wilder ATR).
        # Guard division: only publish when ATR is initialized and strictly positive.
        if ind.dmi.initialized and ind.atr.initialized and ind.atr.value > 0.0:
            atr_value = float(ind.atr.value)
            reg.set(f"dmi_plus_{tf}", 100.0 * float(ind.dmi.pos) / atr_value)
            reg.set(f"dmi_minus_{tf}", 100.0 * float(ind.dmi.neg) / atr_value)

    # ------------------------------------------------------------------
    # Public API (for tests)
    # ------------------------------------------------------------------

    def get_indicators(self, tf: str) -> dict[str, float | None]:
        """Return current indicator values for a given TF (for inspection/tests)."""
        ind = self._inds.get(tf)
        if ind is None:
            return {}

        result: dict[str, float | None] = {}
        result[f"atr_{tf}"] = float(ind.atr.value) if ind.atr.initialized else None
        result[f"rsi_{tf}"] = float(ind.rsi.value) * 100.0 if ind.rsi.initialized else None
        result[f"stoch_{tf}_k"] = float(ind.stoch.value_k) if ind.stoch.initialized else None
        result[f"stoch_{tf}_d"] = float(ind.stoch.value_d) if ind.stoch.initialized else None
        result[f"roc_{tf}"] = float(ind.roc.value) if ind.roc.initialized else None
        result[f"macd_{tf}"] = float(ind.macd.value) if ind.macd.initialized else None
        result[f"ema_{tf}_20"] = float(ind.ema_20.value) if ind.ema_20.initialized else None
        result[f"ema_{tf}_50"] = float(ind.ema_50.value) if ind.ema_50.initialized else None
        result[f"ema_{tf}_200"] = float(ind.ema_200.value) if ind.ema_200.initialized else None
        result[f"sma_{tf}_50"] = float(ind.sma_50.value) if ind.sma_50.initialized else None
        result[f"wma_{tf}_20"] = float(ind.wma_20.value) if ind.wma_20.initialized else None
        if ind.bb.initialized:
            result[f"bb_{tf}_upper"] = float(ind.bb.upper)
            result[f"bb_{tf}_middle"] = float(ind.bb.middle)
            result[f"bb_{tf}_lower"] = float(ind.bb.lower)
            m = float(ind.bb.middle)
            result[f"bb_{tf}_width"] = (float(ind.bb.upper) - float(ind.bb.lower)) / m if m > 0 else 0.0
        if ind.donchian.initialized:
            result[f"donchian_{tf}_upper"] = float(ind.donchian.upper)
            result[f"donchian_{tf}_middle"] = float(ind.donchian.middle)
            result[f"donchian_{tf}_lower"] = float(ind.donchian.lower)
        if ind.keltner.initialized:
            result[f"keltner_{tf}_upper"] = float(ind.keltner.upper)
            result[f"keltner_{tf}_middle"] = float(ind.keltner.middle)
            result[f"keltner_{tf}_lower"] = float(ind.keltner.lower)
        if ind.dmi.initialized and ind.atr.initialized and ind.atr.value > 0.0:
            atr_value = float(ind.atr.value)
            result[f"dmi_plus_{tf}"] = 100.0 * float(ind.dmi.pos) / atr_value
            result[f"dmi_minus_{tf}"] = 100.0 * float(ind.dmi.neg) / atr_value
        else:
            result[f"dmi_plus_{tf}"] = None
            result[f"dmi_minus_{tf}"] = None
        return result

    @staticmethod
    def expected_keys(tf: str) -> list[str]:
        """Return the list of all registry keys published for a given TF."""
        return [
            f"atr_{tf}",
            f"bb_{tf}_upper", f"bb_{tf}_middle", f"bb_{tf}_lower", f"bb_{tf}_width",
            f"donchian_{tf}_upper", f"donchian_{tf}_middle", f"donchian_{tf}_lower",
            f"keltner_{tf}_upper", f"keltner_{tf}_middle", f"keltner_{tf}_lower",
            f"rsi_{tf}",
            f"stoch_{tf}_k", f"stoch_{tf}_d",
            f"roc_{tf}",
            f"macd_{tf}",
            f"ema_{tf}_20", f"ema_{tf}_50", f"ema_{tf}_200",
            f"sma_{tf}_50",
            f"wma_{tf}_20",
            f"dmi_plus_{tf}", f"dmi_minus_{tf}",
        ]
