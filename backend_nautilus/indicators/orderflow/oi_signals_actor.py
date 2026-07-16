"""OISignalsActor — NautilusTrader Actor wrapping OISignalDetector.

Fase 2 Lote 5: ports OISignalDetector from master to Nautilus Actor.

Design:
- OISignalDetector is the single source of truth (copied from master, 1 import edit).
- On bar close: reads OI from OILookup at the bar's CLOSE timestamp (PASS 2
  fix — see `on_bar` below; NOT the bar's open, which lagged OI-derived
  signals a full TF period behind live) + delta from RegistryAdapter, then
  calls on_period_close(tf, data, delta_value, price_open, price_close).
- Publishes all keys from get_all_indicators(tf) to RegistryAdapter.
- Parity window: [2026-02-13, 2026-03-10] (requires OI data in disk).
- No wall-clock: all timestamps from bar.ts_event (sim-time).

Published keys per TF (9 per TF × 5 TFs = 45 total):
  oi_squeeze_{tf}, oi_squeeze_{tf}_bars
  oi_alignment_{tf}, oi_alignment_{tf}_components, oi_alignment_strength_{tf}
  oi_longs_entering_{tf}, oi_shorts_entering_{tf}
  oi_longs_exiting_{tf}, oi_shorts_exiting_{tf}
"""
from __future__ import annotations

import logging
from pathlib import Path

from nautilus_trader.model.data import Bar, TradeTick
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.oi_lookup import OILookup
from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
    INSTRUMENT_ID_STR,
)
from backend_nautilus.indicators.orderflow.oi_signals import OISignalDetector
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)


class OISignalsActor(BaseAccumulatorActor):
    """Thin glue between NautilusTrader and OISignalDetector.

    On each bar close:
    1. Compute bar_close_ms (bar.ts_event, sim-time).
    2. Read OI from OILookup.get(bar_close_ms) — sampled at the bar's CLOSE,
       not its open (PASS 2 fix; matches what a live consumer reading
       "current OI" at bar-close would see, see `on_bar` for the rationale).
    3. Read delta_{tf} from RegistryAdapter (published by DeltaActor).
    4. Read bar open/close prices from the Bar object.
    5. Call on_period_close(tf, data, delta_value, price_open, price_close).
    6. Publish all keys from get_all_indicators(tf) to RegistryAdapter.

    Wall-clock discipline: no time.time() / datetime.now() anywhere.
    Bar close prices come from bar.open / bar.close (sim-time prices).
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths, WU-R2-FIX2): derivado de la raiz del
        # repo (no hardcodeado al clon de un desarrollador especifico) —
        # orderflow -> indicators -> backend_nautilus -> repo. Siempre
        # sobreescrito por los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        strict_warmup: bool = False,
        symbol: str = "btcusdt",
    ) -> None:
        super().__init__(
            registry=registry,
            data_dir=data_dir,
            strict_warmup=strict_warmup,
            tfs=list(TIMEFRAMES.keys()),
            enable_daily_reset=False,
        )
        self._calc = OISignalDetector()
        self._oi_lookup = OILookup(data_dir=self._data_dir, symbol=symbol)

        # Rate-limit the "missing OI data" warning: emit once per contiguous
        # gap PER TIMEFRAME, not once per bar (FIX A/G1 - graceful
        # degradation). FIX H: this actor handles ALL 5 timeframes through a
        # single instance (self._tfs), so a plain bool flag would silence a
        # genuine gap on TF B just because TF A already warned - keyed by tf
        # so each timeframe's "warn once per gap" contract is independent.
        self._warned_missing_oi: dict[str, bool] = {tf: False for tf in self._tfs}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._setup_bar_types()
        self._subscribe_all()
        self._seed_all()

    def _seed_all(self) -> None:
        """No warmup needed — OISignals is pure bar-close driven."""
        for tf in self._tfs:
            self._is_warmed_up[tf] = True

    # ------------------------------------------------------------------
    # Trade tick handler — not used for OI signals, no-op
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        pass

    # ------------------------------------------------------------------
    # Bar close handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = self._tf_from_bar(bar)
        if tf is None:
            return

        # Bar close sim-time in ms
        bar_close_ms = bar.ts_event // 1_000_000

        # PASS 2 fix (OI-lag): sample OI at the bar's CLOSE timestamp, not its
        # OPEN. The previous `period_start_ms = bar_close_ms - tf_duration_ms`
        # looked up OI from a full TF ago (e.g. up to 1 day stale for the 1D
        # TF), lagging oi_change/oi_squeeze/oi_alignment one full period
        # behind LIVE — which always feeds the freshest polled OI at the
        # moment the bar closes (OI REST polling is TF-agnostic, 60s cadence,
        # decoupled from any bar). OILookup.get() snaps internally to its
        # own 5m granularity, so passing bar_close_ms here mirrors exactly
        # what a live consumer reading "current OI" at bar-close would see.
        oi_val = self._oi_lookup.get(bar_close_ms)

        if oi_val is None:
            # FIX A/G1: no OI data for this period (gap, or pre-2026-02-13).
            # Graceful degradation - SKIP the OI signal computation for this
            # bar entirely (publish nothing / leave keys absent) instead of
            # fabricating an impossible oi=0.0.
            #
            # FIX 4 (data-layer re-audit, documentation only): returning here
            # skips every `self._registry.set(...)` call below, so whatever
            # OI-derived keys this actor previously published simply stay at
            # their LAST real value (stale, non-None) for the duration of the
            # gap — a downstream OI condition could still be satisfied by
            # that stale value. This is INTENTIONAL and bt<->live fidelity-
            # safe, NOT a bug: in LIVE, if OI REST polling stalls, the
            # registry ALSO keeps the last polled value (nothing nulls it out
            # either). Nulling only in backtest would be a backtest-only
            # divergence from live behavior — exactly the fidelity break this
            # project forbids. Proper stale-OI gating is deferred to the
            # Nivel-2/P1.3 freshness wiring; until then, both backtest and
            # live share the same (stale-persists) behavior.
            if not self._warned_missing_oi.get(tf, False):
                logger.warning(
                    "OISignalsActor: no OI data for bar_close_ms=%d (tf=%s) - "
                    "skipping OI signal computation for this bar (NOT fabricating "
                    "0.0). Further gaps in this contiguous window are silenced "
                    "until data resumes.",
                    bar_close_ms, tf,
                )
                self._warned_missing_oi[tf] = True
            return

        self._warned_missing_oi[tf] = False

        # Delta for this TF from registry (published by DeltaActor)
        delta_key = f"delta_{tf}"
        delta_val = self._registry.get(delta_key)
        if delta_val is None:
            delta_val = 0.0
        else:
            delta_val = float(delta_val)

        # Bar prices
        price_open = float(bar.open)
        price_close = float(bar.close)

        # Build data dict matching master module.py on_period_close_sync call
        data = {
            "oi": oi_val,
            "delta": delta_val,
            "open": price_open,
            "close": price_close,
        }

        # Call detector
        self._calc.on_period_close(
            timeframe=tf,
            data=data,
            delta_value=delta_val,
            price_open=price_open,
            price_close=price_close,
        )

        # Publish all indicator keys for this TF
        indicators = self._calc.get_all_indicators(tf)
        for key, val in indicators.items():
            self._registry.set(key, val)
