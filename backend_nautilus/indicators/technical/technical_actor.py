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
    macd_{tf}                 — MACD line: EMA12 - EMA26
    macd_signal_{tf}          — signal line: EMA9 of the MACD line
    macd_hist_{tf}            — histogram: macd - macd_signal

  Trend / Moving Averages:
    ema_{tf}_20               — ExponentialMovingAverage(20)
    ema_{tf}_50               — ExponentialMovingAverage(50)
    ema_{tf}_200              — ExponentialMovingAverage(200)
    sma_{tf}_50               — SimpleMovingAverage(50)
    wma_{tf}_20               — WeightedMovingAverage(20)
    dmi_plus_{tf}             — DirectionalMovement(14) positive DI
    dmi_minus_{tf}            — DirectionalMovement(14) negative DI
    adx_{tf}                  — hand-rolled Wilder ADX(14): RMA of DX over DI+/DI-

  Derived (ADR-0012, Pass 1 improvements):
    bb_{tf}_pctb              — %B: (close - lower) / (upper - lower)
    macd_cross_{tf}           — one-bar cross flag: macd_{tf} vs macd_signal_{tf}
    stoch_cross_{tf}          — one-bar cross flag: stoch_{tf}_k vs stoch_{tf}_d
    ema_20_50_cross_{tf}      — one-bar cross flag: ema_{tf}_20 vs ema_{tf}_50

Total: 30 keys × 5 TFs = 150 registry entries.

Notes:
  - MACD: macd_{tf} is the MACD line (fast EMA - slow EMA); NautilusTrader's
    MovingAverageConvergenceDivergence exposes only that difference. The signal
    line and histogram are hand-rolled here: macd_signal_{tf} is an
    ExponentialMovingAverage(9) fed with the MACD line value, and macd_hist_{tf}
    is macd - macd_signal. The signal EMA seeds from the FIRST initialized MACD
    value (not from a pre-computed full history) — this is the standard streaming
    behaviour and is bit-identical in backtest and live, so fidelity holds.
    macd_signal_{tf} / macd_hist_{tf} are published only once the signal EMA is
    initialized (9 MACD-line samples after the MACD line itself initializes).
  - Bollinger Bands are computed on the typical price (high + low + close) / 3 with a
    population standard deviation; the middle band is an SMA of the typical price (NOT an EMA).
  - dmi_plus_{tf} / dmi_minus_{tf} are canonical DI% oscillators in [0, 100]:
    100 * Wilder-smoothed(±DM) / ATR, using the same-period Wilder ATR(14). They are
    published only when the Wilder ATR is initialized and strictly positive (guards the
    division; skipped/None otherwise).
  - adx_{tf} is a hand-rolled Wilder ADX(14) (NautilusTrader ships no ADX built-in).
    It is fed the Wilder-smoothed ±DM (dmi.pos / dmi.neg) directly: the ATR
    normalization present in DI% CANCELS inside DX, so DX = 100 * |pos - neg| /
    (pos + neg) needs neither ATR nor an atr>0 guard. First ADX = simple average of
    the first 14 DX samples (classic Wilder seeding), then Wilder RMA. Range [0, 100];
    published only once initialized (never 0.0 during warmup). See _WilderAdx.
  - bb_{tf}_width = (upper - lower) / middle when middle > 0, else 0.0.
  - bb_{tf}_pctb = (close - lower) / (upper - lower) — %B, in [0,1] on a normal band
    (can exceed the range on a breakout). Guards the flat-band division (upper==lower)
    and the bb warmup itself (None until bb.initialized).
  - Stochastics: classic SLOW form — Stochastics(14, 3, slowing=3,
    ma_type=SIMPLE, d_method="moving_average") so %K = SMA(fast %K, 3) and
    %D = SMA(%K, 3) (verified against a hand-computed reference sequence).
  - RateOfChange(15): NautilusTrader's ROC compares the current price against
    `_prices[0]` of a maxlen=`period` deque, so the EFFECTIVE lookback is
    `period - 1` bars. period=15 -> a true 14-bar ROC (empirically verified:
    roc.value at t == (close[t] - close[t-14]) / close[t-14]).
  - macd_cross_{tf} / stoch_cross_{tf} / ema_20_50_cross_{tf}: one-bar numeric
    cross flags (+1.0 = crossed up THIS bar, -1.0 = crossed down THIS bar,
    0.0 = no cross), so YAML triggers can compare with `==`. A cross is
    detected by comparing sign(a - b) this bar vs the PREVIOUS bar (deque of
    size 1 per (indicator, tf), reset-free — sim-time bar-close driven, no
    wall-clock). Emitted as 0.0 (not None) once BOTH inputs are initialized;
    None while either input is still warming up (never a fabricated 0.0 before
    both series exist).
  - ADR-0012 convergence gate: `initialized == True` only means a recursive
    smoother (EMA/Wilder RMA/MACD/BOCPD) has SEEDED, not that it has shed its
    cold-start bias (~3x the slowest feeding period). Each (indicator, tf) now
    tracks a fed-bar counter (`_TFIndicators.fed`); `_publish()`/`get_indicators()`
    gate on `initialized AND fed_count >= _CONVERGE_BARS[name]` (see
    `_CONVERGE_BARS` below and `docs/ADR/ADR-0012-highTF-cache-convergence-mask.md`).
    Finite-window indicators (SMA/WMA/Donchian/Stoch/ROC/BB) get a threshold
    equal to their window, making the gate a no-op (converged == initialized).
    High-TF recursive keys (ema_4h_200, ema_1D_200, ema_1D_50, macd_1D,
    macd_signal_1D, macd_hist_1D, adx_1D) stay None far longer than
    `initialized` alone would suggest — by design, this is the fix.
  - All keys are published only when the indicator is initialized AND converged
    (see above). Before that, keys are absent (RegistryAdapter.get returns
    None); they are never published as a fabricated 0.0.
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

# ADR-0012 §1 convergence table — bars (NOT calendar days; day-equivalents
# differ per TF because bars/day differs, but the bar THRESHOLD is fixed per
# indicator across all 5 TFs). Finite-window indicators get a threshold equal
# to their init window (gate is a no-op vs `.initialized`). Recursive/chained
# smoothers get ~3x their slowest feeding period (or the documented chain
# total) so cold-start bias has shed before publish.
_CONVERGE_BARS: dict[str, int] = {
    "roc": 15,
    "stoch": 17,
    "donchian": 20,
    "bb": 20,
    "wma_20": 20,
    "sma_50": 50,
    "atr": 42,
    "rsi": 42,
    "dmi": 42,
    "adx": 84,
    "ema_20": 60,
    "keltner": 60,
    "ema_50": 150,
    "ema_200": 600,
    "macd": 78,
    "macd_signal": 87,
}


class _WilderAdx:
    """Hand-rolled Wilder Average Directional Index (ADX).

    NautilusTrader ships DirectionalMovement (Wilder-smoothed ±DM) but no ADX,
    so this fills the gap. Pure and unit-testable: `update_raw(pos, neg)` plus
    `.value` / `.initialized`. No wall-clock, no hidden state — deterministic.

    Canonical Wilder definition:
        DI+ = 100 * smoothed(+DM) / ATR ;  DI- = 100 * smoothed(-DM) / ATR
        DX  = 100 * |DI+ - DI-| / (DI+ + DI-)
        ADX = Wilder RMA of DX over `period`

    The ATR normalization (and the factor 100) CANCEL inside DX, so we feed the
    raw Wilder-smoothed ±DM directly:
        DX = 100 * |pos - neg| / (pos + neg)
    This is numerically cleaner and removes the atr>0 dependency. Do NOT
    "simplify" this back to a DI% division — the cancellation is intentional.

    Seeding (classic Wilder): the first ADX value is the SIMPLE average of the
    first `period` DX values; thereafter adx = (prev_adx*(period-1) + dx)/period.
    `initialized` flips True only once `period` DX samples have been collected;
    before that `.value` is 0.0 and MUST NOT be published (fidelity: no fabricated
    0.0 during warmup). The caller feeds this only when dmi.initialized is True,
    so DX collection begins from the first valid Wilder ±DM.
    """

    def __init__(self, period: int = 14) -> None:
        self._period = period
        self._dx_seed: list[float] = []
        self._adx: float | None = None
        self._initialized = False

    def update_raw(self, pos: float, neg: float) -> None:
        denom = pos + neg
        # Perfectly flat (no directional movement): DX = 0.0 (TradingView convention).
        dx = 100.0 * abs(pos - neg) / denom if denom > 0.0 else 0.0
        if self._adx is None:
            # Warmup: collect the first `period` DX values, then seed with their mean.
            self._dx_seed.append(dx)
            if len(self._dx_seed) >= self._period:
                self._adx = sum(self._dx_seed) / self._period
                self._initialized = True
        else:
            self._adx = (self._adx * (self._period - 1) + dx) / self._period

    @property
    def value(self) -> float:
        return self._adx if self._adx is not None else 0.0

    @property
    def initialized(self) -> bool:
        return self._initialized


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
    # Classic SLOW stochastic: %K = SMA(fast %K, slowing=3), %D = SMA(%K, 3)
    # (verified empirically against a hand-computed reference — see module
    # docstring). ma_type=SIMPLE is required: the Nautilus default is
    # EXPONENTIAL, which would NOT reproduce the classic (14,3,3) form.
    stoch: Stochastics = field(
        default_factory=lambda: Stochastics(
            14, 3, slowing=3, ma_type=MovingAverageType.SIMPLE, d_method="moving_average"
        )
    )
    # period=15: NautilusTrader's ROC lookback is period-1 bars (compares
    # against `_prices[0]` of a maxlen=period deque) -> a TRUE 14-bar ROC.
    roc: RateOfChange = field(default_factory=lambda: RateOfChange(15))
    macd: MovingAverageConvergenceDivergence = field(
        default_factory=lambda: MovingAverageConvergenceDivergence(12, 26)
    )
    # Signal line: EMA(9) of the MACD line. Nautilus's MACD exposes no signal/hist,
    # so the signal EMA is fed the MACD line value in _update_indicators.
    macd_signal: ExponentialMovingAverage = field(
        default_factory=lambda: ExponentialMovingAverage(9)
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
    # Hand-rolled Wilder ADX(14) fed from dmi.pos / dmi.neg (see _update_indicators).
    adx: _WilderAdx = field(default_factory=lambda: _WilderAdx(14))

    # ADR-0012 convergence gate: per-(indicator) successful-feed counters,
    # keyed by the same names used in `_CONVERGE_BARS`. Incremented exactly
    # once per successful feed at the existing success sites in
    # `_update_indicators` — no double-count with `.initialized`.
    fed: dict[str, int] = field(default_factory=dict)

    # Cross-flag state: previous bar's sign(a - b) per cross pair, so
    # `_update_indicators`/`_publish` can detect a THIS-bar sign flip.
    # None = no previous reading yet (either input still warming up).
    prev_macd_sign: int | None = None
    prev_stoch_sign: int | None = None
    prev_ema_20_50_sign: int | None = None

    # Current-bar cross flag values (computed in `_update_indicators`, read
    # by `_publish`/`get_indicators`). None while either input is warming up;
    # 0.0/±1.0 once both inputs are initialized.
    cross_macd: float | None = None
    cross_stoch: float | None = None
    cross_ema_20_50: float | None = None

    # Last-fed bar close, needed for bb_{tf}_pctb (%B uses the raw close,
    # which BollingerBands itself does not expose). Set once per bar in
    # `_update_indicators`, before `_publish` reads it.
    last_close: float | None = None


class TechnicalIndicatorsActor(Actor):
    """NautilusTrader Actor for Módulo 3.3 — built-in technical indicators.

    Subscribes to Bar closes for all 5 timeframes. On each bar close,
    updates the relevant indicators and publishes 26 keys per TF to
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
        ind.last_close = bar.close.as_double()

        # All handle_bar-capable indicators. `name` is the _CONVERGE_BARS key
        # (ADR-0012 fed-counter) — feeding it here composes with, and never
        # duplicates, the existing `initialized` gate.
        dmi_updated_this_bar = False
        for name, indicator in (
            ("atr", ind.atr),
            ("bb", ind.bb),
            ("donchian", ind.donchian),
            ("keltner", ind.keltner),
            ("rsi", ind.rsi),
            ("stoch", ind.stoch),
            ("roc", ind.roc),
            ("ema_20", ind.ema_20),
            ("ema_50", ind.ema_50),
            ("ema_200", ind.ema_200),
            ("sma_50", ind.sma_50),
            ("wma_20", ind.wma_20),
            ("dmi", ind.dmi),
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
                ind.fed[name] = ind.fed.get(name, 0) + 1
                if indicator is ind.dmi:
                    dmi_updated_this_bar = True

        # MACD: uses update_raw(close) — handle_bar is buggy in this build
        macd_name = type(ind.macd).__name__ + ".update_raw"
        macd_updated_this_bar = False
        try:
            ind.macd.update_raw(bar.close.as_double())
        except Exception as exc:
            self._warn_indicator_failure(macd_name, ind.tf, exc)
        else:
            macd_updated_this_bar = True
            self._reset_indicator_failure(macd_name, ind.tf)
            ind.fed["macd"] = ind.fed.get("macd", 0) + 1

        # MACD signal line: EMA(9) of the MACD line. Fed ONCE per bar, ONLY after
        # the MACD line is initialized AND it actually updated on THIS bar — its
        # first value seeds the signal EMA (standard streaming behaviour,
        # identical in backtest and live). Guarding on `macd_updated_this_bar`
        # (not just `.initialized`) prevents feeding a stale/duplicate MACD
        # value into the signal EMA when `update_raw` raised above: `.initialized`
        # stays True after a failed update because it reflects the PREVIOUS
        # successful call, not this bar's outcome. Without this guard a failure
        # here permanently biases macd_signal (duplicate sample in its EMA).
        if ind.macd.initialized and macd_updated_this_bar:
            try:
                ind.macd_signal.update_raw(float(ind.macd.value))
            except Exception as exc:
                self._warn_indicator_failure("MACDSignalEMA.update_raw", ind.tf, exc)
            else:
                self._reset_indicator_failure("MACDSignalEMA.update_raw", ind.tf)
                ind.fed["macd_signal"] = ind.fed.get("macd_signal", 0) + 1

        # ADX: hand-rolled Wilder ADX fed from the just-updated DMI's Wilder-smoothed
        # ±DM. Fed ONCE per bar, ONLY when the DMI is initialized AND it actually
        # updated on THIS bar. Same rationale as macd_signal above: `ind.dmi
        # .initialized` alone stays True after a failed `handle_bar` (it reflects
        # a PRIOR successful call), so guarding on it alone would feed ADX's
        # Wilder RMA a duplicate DX sample from the previous bar's pos/neg,
        # permanently biasing `adx_{tf}` for all subsequent bars. The ATR
        # normalization cancels inside DX so pos/neg are fed raw (see _WilderAdx).
        if ind.dmi.initialized and dmi_updated_this_bar:
            try:
                ind.adx.update_raw(float(ind.dmi.pos), float(ind.dmi.neg))
            except Exception as exc:
                self._warn_indicator_failure("WilderAdx.update_raw", ind.tf, exc)
            else:
                self._reset_indicator_failure("WilderAdx.update_raw", ind.tf)
                ind.fed["adx"] = ind.fed.get("adx", 0) + 1

        # Cross flags — computed LAST, after every input for this bar has
        # already been updated above. Gated on the SAME ADR-0012 convergence
        # threshold as their raw inputs (not merely `.initialized`): a cross
        # flag is sign(a - b) of two cold-start-biased EMAs/lines, so if it
        # published before both inputs shed their cold-start bias it would
        # reintroduce the exact chunk-boundary artifact ADR-0012 closes, via
        # a derived key. `both_initialized` below therefore means "both
        # inputs initialized AND converged".
        macd_conv = (
            ind.macd.initialized
            and ind.macd_signal.initialized
            and self._converged(ind, "macd")
            and self._converged(ind, "macd_signal")
        )
        ind.cross_macd = self._update_cross(
            ind,
            "prev_macd_sign",
            macd_conv,
            float(ind.macd.value) if ind.macd.initialized else 0.0,
            float(ind.macd_signal.value) if ind.macd_signal.initialized else 0.0,
        )
        stoch_conv = ind.stoch.initialized and self._converged(ind, "stoch")
        ind.cross_stoch = self._update_cross(
            ind,
            "prev_stoch_sign",
            stoch_conv,
            float(ind.stoch.value_k) if ind.stoch.initialized else 0.0,
            float(ind.stoch.value_d) if ind.stoch.initialized else 0.0,
        )
        ema_conv = (
            ind.ema_20.initialized
            and ind.ema_50.initialized
            and self._converged(ind, "ema_20")
            and self._converged(ind, "ema_50")
        )
        ind.cross_ema_20_50 = self._update_cross(
            ind,
            "prev_ema_20_50_sign",
            ema_conv,
            float(ind.ema_20.value) if ind.ema_20.initialized else 0.0,
            float(ind.ema_50.value) if ind.ema_50.initialized else 0.0,
        )

    @staticmethod
    def _update_cross(
        ind: _TFIndicators,
        prev_attr: str,
        both_initialized: bool,
        a: float,
        b: float,
    ) -> float | None:
        """One-bar numeric cross flag: +1.0 up, -1.0 down, 0.0 no cross.

        A cross is a sign(a - b) flip vs the PREVIOUS bar's sign, stored per
        (indicator, tf) in `prev_attr`. Returns None (and resets `prev_attr`)
        while either input is still warming up — never a fabricated 0.0
        before both series actually exist. Sim-time / bar-close driven only,
        deterministic, no wall-clock.
        """
        if not both_initialized:
            setattr(ind, prev_attr, None)
            return None

        diff = a - b
        sign = 1 if diff > 0.0 else (-1 if diff < 0.0 else 0)
        prev_sign = getattr(ind, prev_attr)

        flag = 0.0
        if prev_sign is not None:
            if prev_sign <= 0 and sign > 0:
                flag = 1.0
            elif prev_sign >= 0 and sign < 0:
                flag = -1.0

        setattr(ind, prev_attr, sign)
        return flag

    # ------------------------------------------------------------------
    # Internal: publish keys to registry
    # ------------------------------------------------------------------

    @staticmethod
    def _converged(ind: _TFIndicators, name: str) -> bool:
        """ADR-0012 gate: has this (indicator, tf) shed its cold-start bias?

        Finite-window indicators have a threshold equal to their init window,
        making this a no-op vs `.initialized` (converged == initialized).
        Recursive/chained smoothers get a higher threshold (~3x the slowest
        feeding period, or the documented chain total) so high-TF keys stay
        None past `.initialized` until the cold-start bias has shed.
        """
        return ind.fed.get(name, 0) >= _CONVERGE_BARS[name]

    def _publish(self, ind: _TFIndicators, tf: str) -> None:
        """Write all indicator keys for this TF to the registry."""
        reg = self._registry

        # ATR
        if ind.atr.initialized and self._converged(ind, "atr"):
            reg.set(f"atr_{tf}", ind.atr.value)

        # Bollinger Bands
        if ind.bb.initialized and self._converged(ind, "bb"):
            upper = float(ind.bb.upper)
            middle = float(ind.bb.middle)
            lower = float(ind.bb.lower)
            reg.set(f"bb_{tf}_upper", upper)
            reg.set(f"bb_{tf}_middle", middle)
            reg.set(f"bb_{tf}_lower", lower)
            width = (upper - lower) / middle if middle > 0 else 0.0
            reg.set(f"bb_{tf}_width", width)
            # %B: position of close within the band, in [0,1] on a normal
            # (non-breakout) bar. Flat band (upper == lower) is a degenerate
            # division — guarded (never a fabricated value). Explicitly set
            # None on the flat-band branch: RegistryAdapter keys persist, so
            # merely skipping the `.set()` here would leave the PREVIOUS
            # bar's stale value visible to consumers instead of clearing it.
            band_range = upper - lower
            if band_range != 0.0 and ind.last_close is not None:
                reg.set(f"bb_{tf}_pctb", (ind.last_close - lower) / band_range)
            else:
                reg.set(f"bb_{tf}_pctb", None)

        # Donchian Channel
        if ind.donchian.initialized and self._converged(ind, "donchian"):
            reg.set(f"donchian_{tf}_upper", float(ind.donchian.upper))
            reg.set(f"donchian_{tf}_middle", float(ind.donchian.middle))
            reg.set(f"donchian_{tf}_lower", float(ind.donchian.lower))

        # Keltner Channel
        if ind.keltner.initialized and self._converged(ind, "keltner"):
            reg.set(f"keltner_{tf}_upper", float(ind.keltner.upper))
            reg.set(f"keltner_{tf}_middle", float(ind.keltner.middle))
            reg.set(f"keltner_{tf}_lower", float(ind.keltner.lower))

        # RSI — Nautilus returns [0, 1]; scale to [0, 100] for YAML compatibility
        if ind.rsi.initialized and self._converged(ind, "rsi"):
            reg.set(f"rsi_{tf}", float(ind.rsi.value) * 100.0)

        # Stochastics
        if ind.stoch.initialized and self._converged(ind, "stoch"):
            reg.set(f"stoch_{tf}_k", float(ind.stoch.value_k))
            reg.set(f"stoch_{tf}_d", float(ind.stoch.value_d))

        # Rate of Change
        if ind.roc.initialized and self._converged(ind, "roc"):
            reg.set(f"roc_{tf}", float(ind.roc.value))

        # MACD line
        if ind.macd.initialized and self._converged(ind, "macd"):
            reg.set(f"macd_{tf}", float(ind.macd.value))

        # MACD signal + histogram. Signal is EMA(9) of the MACD line; hist =
        # macd - signal. Published only once the signal EMA is initialized AND
        # converged (which implies the MACD line was already initialized when
        # it was fed).
        if ind.macd_signal.initialized and self._converged(ind, "macd_signal"):
            macd_line = float(ind.macd.value)
            macd_sig = float(ind.macd_signal.value)
            reg.set(f"macd_signal_{tf}", macd_sig)
            reg.set(f"macd_hist_{tf}", macd_line - macd_sig)

        # EMAs
        if ind.ema_20.initialized and self._converged(ind, "ema_20"):
            reg.set(f"ema_{tf}_20", float(ind.ema_20.value))
        if ind.ema_50.initialized and self._converged(ind, "ema_50"):
            reg.set(f"ema_{tf}_50", float(ind.ema_50.value))
        if ind.ema_200.initialized and self._converged(ind, "ema_200"):
            reg.set(f"ema_{tf}_200", float(ind.ema_200.value))

        # SMA
        if ind.sma_50.initialized and self._converged(ind, "sma_50"):
            reg.set(f"sma_{tf}_50", float(ind.sma_50.value))

        # WMA
        if ind.wma_20.initialized and self._converged(ind, "wma_20"):
            reg.set(f"wma_{tf}_20", float(ind.wma_20.value))

        # DMI — canonical DI% = 100 * Wilder-smoothed(±DM) / ATR (same-period Wilder ATR).
        # Guard division: only publish when ATR is initialized and strictly positive.
        if (
            ind.dmi.initialized
            and self._converged(ind, "dmi")
            and ind.atr.initialized
            and ind.atr.value > 0.0
        ):
            atr_value = float(ind.atr.value)
            reg.set(f"dmi_plus_{tf}", 100.0 * float(ind.dmi.pos) / atr_value)
            reg.set(f"dmi_minus_{tf}", 100.0 * float(ind.dmi.neg) / atr_value)

        # ADX — hand-rolled Wilder ADX(14). No ATR guard needed (the ATR cancels
        # in DX). Published only once initialized AND converged; never
        # fabricated as 0.0 in warmup.
        if ind.adx.initialized and self._converged(ind, "adx"):
            reg.set(f"adx_{tf}", float(ind.adx.value))

        # Cross flags — published whenever computed AND the inputs have
        # converged (None while either input is still warming up or hasn't
        # shed its cold-start bias yet; 0.0/±1.0 once both are converged).
        # `ind.cross_*` is already None pre-convergence (see the gate in
        # `_update_indicators`) — this mirrors that gate explicitly, same
        # pattern as the raw keys above (belt-and-suspenders).
        if ind.cross_macd is not None and self._converged(ind, "macd") and self._converged(ind, "macd_signal"):
            reg.set(f"macd_cross_{tf}", ind.cross_macd)
        if ind.cross_stoch is not None and self._converged(ind, "stoch"):
            reg.set(f"stoch_cross_{tf}", ind.cross_stoch)
        if (
            ind.cross_ema_20_50 is not None
            and self._converged(ind, "ema_20")
            and self._converged(ind, "ema_50")
        ):
            reg.set(f"ema_20_50_cross_{tf}", ind.cross_ema_20_50)

    # ------------------------------------------------------------------
    # Public API (for tests)
    # ------------------------------------------------------------------

    def get_indicators(self, tf: str) -> dict[str, float | None]:
        """Return current indicator values for a given TF (for inspection/tests)."""
        ind = self._inds.get(tf)
        if ind is None:
            return {}

        result: dict[str, float | None] = {}
        conv = self._converged
        result[f"atr_{tf}"] = float(ind.atr.value) if ind.atr.initialized and conv(ind, "atr") else None
        result[f"rsi_{tf}"] = (
            float(ind.rsi.value) * 100.0 if ind.rsi.initialized and conv(ind, "rsi") else None
        )
        stoch_ok = ind.stoch.initialized and conv(ind, "stoch")
        result[f"stoch_{tf}_k"] = float(ind.stoch.value_k) if stoch_ok else None
        result[f"stoch_{tf}_d"] = float(ind.stoch.value_d) if stoch_ok else None
        result[f"roc_{tf}"] = float(ind.roc.value) if ind.roc.initialized and conv(ind, "roc") else None
        result[f"macd_{tf}"] = float(ind.macd.value) if ind.macd.initialized and conv(ind, "macd") else None
        if ind.macd_signal.initialized and conv(ind, "macd_signal"):
            result[f"macd_signal_{tf}"] = float(ind.macd_signal.value)
            result[f"macd_hist_{tf}"] = float(ind.macd.value) - float(ind.macd_signal.value)
        else:
            result[f"macd_signal_{tf}"] = None
            result[f"macd_hist_{tf}"] = None
        result[f"adx_{tf}"] = float(ind.adx.value) if ind.adx.initialized and conv(ind, "adx") else None
        result[f"ema_{tf}_20"] = (
            float(ind.ema_20.value) if ind.ema_20.initialized and conv(ind, "ema_20") else None
        )
        result[f"ema_{tf}_50"] = (
            float(ind.ema_50.value) if ind.ema_50.initialized and conv(ind, "ema_50") else None
        )
        result[f"ema_{tf}_200"] = (
            float(ind.ema_200.value) if ind.ema_200.initialized and conv(ind, "ema_200") else None
        )
        result[f"sma_{tf}_50"] = (
            float(ind.sma_50.value) if ind.sma_50.initialized and conv(ind, "sma_50") else None
        )
        result[f"wma_{tf}_20"] = (
            float(ind.wma_20.value) if ind.wma_20.initialized and conv(ind, "wma_20") else None
        )
        if ind.bb.initialized and conv(ind, "bb"):
            upper = float(ind.bb.upper)
            middle = float(ind.bb.middle)
            lower = float(ind.bb.lower)
            result[f"bb_{tf}_upper"] = upper
            result[f"bb_{tf}_middle"] = middle
            result[f"bb_{tf}_lower"] = lower
            result[f"bb_{tf}_width"] = (upper - lower) / middle if middle > 0 else 0.0
            band_range = upper - lower
            result[f"bb_{tf}_pctb"] = (
                (ind.last_close - lower) / band_range
                if band_range != 0.0 and ind.last_close is not None
                else None
            )
        else:
            result[f"bb_{tf}_pctb"] = None
        if ind.donchian.initialized and conv(ind, "donchian"):
            result[f"donchian_{tf}_upper"] = float(ind.donchian.upper)
            result[f"donchian_{tf}_middle"] = float(ind.donchian.middle)
            result[f"donchian_{tf}_lower"] = float(ind.donchian.lower)
        if ind.keltner.initialized and conv(ind, "keltner"):
            result[f"keltner_{tf}_upper"] = float(ind.keltner.upper)
            result[f"keltner_{tf}_middle"] = float(ind.keltner.middle)
            result[f"keltner_{tf}_lower"] = float(ind.keltner.lower)
        if ind.dmi.initialized and conv(ind, "dmi") and ind.atr.initialized and ind.atr.value > 0.0:
            atr_value = float(ind.atr.value)
            result[f"dmi_plus_{tf}"] = 100.0 * float(ind.dmi.pos) / atr_value
            result[f"dmi_minus_{tf}"] = 100.0 * float(ind.dmi.neg) / atr_value
        else:
            result[f"dmi_plus_{tf}"] = None
            result[f"dmi_minus_{tf}"] = None
        result[f"macd_cross_{tf}"] = (
            ind.cross_macd if conv(ind, "macd") and conv(ind, "macd_signal") else None
        )
        result[f"stoch_cross_{tf}"] = ind.cross_stoch if conv(ind, "stoch") else None
        result[f"ema_20_50_cross_{tf}"] = (
            ind.cross_ema_20_50 if conv(ind, "ema_20") and conv(ind, "ema_50") else None
        )
        return result

    @staticmethod
    def expected_keys(tf: str) -> list[str]:
        """Return the list of all registry keys published for a given TF."""
        return [
            f"atr_{tf}",
            f"bb_{tf}_upper", f"bb_{tf}_middle", f"bb_{tf}_lower", f"bb_{tf}_width", f"bb_{tf}_pctb",
            f"donchian_{tf}_upper", f"donchian_{tf}_middle", f"donchian_{tf}_lower",
            f"keltner_{tf}_upper", f"keltner_{tf}_middle", f"keltner_{tf}_lower",
            f"rsi_{tf}",
            f"stoch_{tf}_k", f"stoch_{tf}_d",
            f"roc_{tf}",
            f"macd_{tf}", f"macd_signal_{tf}", f"macd_hist_{tf}",
            f"ema_{tf}_20", f"ema_{tf}_50", f"ema_{tf}_200",
            f"sma_{tf}_50",
            f"wma_{tf}_20",
            f"dmi_plus_{tf}", f"dmi_minus_{tf}",
            f"adx_{tf}",
            f"macd_cross_{tf}", f"stoch_cross_{tf}", f"ema_20_50_cross_{tf}",
        ]
