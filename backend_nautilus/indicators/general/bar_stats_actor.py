"""BarStatsActor — NautilusTrader Actor that wraps BarStatsCalculator.

Fase 2 Lote 2: ports BarStats from master to Nautilus Actor.

Design:
- The calculator is the pinned native port of ``bar_stats.BarStatsCalculator``
  (the Python class stays the parity oracle). The digest below is part of the
  Cribado code hash, so a different binary always yields a new cache identity.
- BarStatsActor injects OI from OILookup before bar close (FIDELITY CRITICAL).
- OI injection ordering: update_oi() BEFORE update_trade() at bar boundary
  (replicates module.py:606-610 — update_oi FIRST, push_period_bar AFTER).
- No warmup (pure tick + OILookup; kline seed not required).
- No time.time() or datetime.now() (I-7).
"""
from __future__ import annotations

import logging
from pathlib import Path

from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import TradeTick, DataType
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.oi_lookup import OILookup
from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
    INSTRUMENT_ID_STR,
)
from backend_nautilus.indicators.general.bar_stats import _period_start_ms
from backend_nautilus.native.barstats_native import load_native
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

BAR_STATS_NATIVE_SHA256 = "6e0776e5d89b4b1d8465d9f52d437db4855642577d359abec275e22cbd4140b7"
BarStatsCalculator = load_native(BAR_STATS_NATIVE_SHA256).BarStatsCalculator


class BarStatsActor(BaseAccumulatorActor):
    """Thin glue between NautilusTrader and BarStatsCalculator.

    OI Injection Ordering (FIDELITY CRITICAL):
    When a tick crosses a 5m (or longer) bar boundary, we must inject OI for the
    NEW period BEFORE update_trade() — because update_trade() uses _last_oi to compute
    oi_change for the CLOSING bar. This mirrors master module.py:606-610 where
    update_oi() is called before push_period_bar().

    Concretely: detect period boundary, call update_oi(OILookup.get(new_ps_ms)) for
    the SMALLEST TF that crossed (which injects OI for all TFs simultaneously via
    update_oi() setting _last_oi), then call update_trade().
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths): derivado de la raiz del repo (no
        # hardcodeado al clon de un desarrollador especifico) — general ->
        # indicators -> backend_nautilus -> repo. Siempre sobreescrito por
        # los callers reales.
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
        self._bar_stats_calc = BarStatsCalculator()
        self._oi_lookup = OILookup(data_dir=self._data_dir, symbol=symbol)

        # Track period_start_ms per TF to detect bar boundary before calling update_trade
        self._last_ps_ms: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}
        # Orden por duración para la inyección de OI: fijo, se ordena una vez.
        self._tfs_by_duration: list[tuple[str, int]] = sorted(TIMEFRAMES.items(), key=lambda x: x[1])

        # Rate-limit the "missing OI data" warning: emit once per contiguous
        # gap, not once per boundary crossing (FIX A/G1 — graceful degradation).
        self._warned_missing_oi: bool = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._setup_bar_types()
        self._subscribe_all()
        self._seed_all()

    def _seed_all(self) -> None:
        """No-op: BarStats is pure tick + OILookup, no kline warmup needed."""
        for tf in self._tfs:
            self._is_warmed_up[tf] = True

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        ts_ms = tick.ts_event // 1_000_000

        # Build trade dict
        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade = {
            "timestamp": ts_ms,
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
        }

        # OI injection ordering (FIDELITY CRITICAL):
        # Detect if any TF crosses a new bar boundary. If so, inject OI for the
        # smallest-duration TF that crossed (all TFs share the same _last_oi
        # in BarStatsCalculator, so one injection suffices — update_oi() sets
        # _last_oi and marks _oi_updated for all TFs).
        #
        # We use the SMALLEST TF's new period_start_ms for OI injection because:
        # - Smallest TF has the tightest bar alignment to the OI parquet timestamps
        # - The 5m OI granularity matches the 5m bar exactly
        # - For longer TFs, the same OI value is injected (correct per design)
        smallest_crossing_ps_ms: int | None = None
        # Period start de cada TF, calculado una vez por trade y reusado abajo.
        period_starts = {tf: _period_start_ms(ts_ms, duration) for tf, duration in TIMEFRAMES.items()}
        for tf, _duration in self._tfs_by_duration:
            ps = period_starts[tf]
            if ps > self._last_ps_ms[tf]:
                if smallest_crossing_ps_ms is None:
                    smallest_crossing_ps_ms = ps
                # Don't break — we want to track all TFs below

        if smallest_crossing_ps_ms is not None:
            # Inject OI before bar close (mirrors module.py:606-607)
            oi_val = self._oi_lookup.get(smallest_crossing_ps_ms)
            if oi_val is not None:
                self._bar_stats_calc.update_oi(oi_val)
                self._warned_missing_oi = False
            else:
                # FIX A/G1: no OI data for this period (gap, or pre-2026-02-13).
                # Graceful degradation — do NOT call update_oi() at all (leaving
                # _last_oi/_oi_updated untouched) instead of fabricating an
                # impossible oi=0.0. Downstream: oi_change stays None for bars
                # closed during this gap, exactly as if OI was never injected.
                if not self._warned_missing_oi:
                    logger.warning(
                        "BarStatsActor: no OI data for period_start_ms=%d - "
                        "skipping OI injection (NOT fabricating 0.0). Further "
                        "gaps in this contiguous window are silenced until "
                        "data resumes.",
                        smallest_crossing_ps_ms,
                    )
                    self._warned_missing_oi = True

        # Update last_ps_ms tracking BEFORE update_trade (so we don't double-inject)
        for tf, ps in period_starts.items():
            if ps > self._last_ps_ms[tf]:
                self._last_ps_ms[tf] = ps

        # Now call update_trade — uses _last_oi that was just updated (if any crossing)
        result = self._bar_stats_calc.update_trade(trade)

        # Publish all 45 keys to registry
        for tf, indicators in result.items():
            for key, value in indicators.items():
                self._registry.set(key, value)

        # Publish bar_stats_4h_history (FIDELITY: master publishes this per-trade in
        # process_trade_sync:493 AND at bar close in on_period_close_sync:611).
        self._registry.set(
            "bar_stats_4h_history",
            self._bar_stats_calc.get_history("4h"),
        )

    # ------------------------------------------------------------------
    # Bar handler — not used for BarStats (pure tick-driven), but registered
    # for compatibility with BaseAccumulatorActor's _subscribe_all()
    # ------------------------------------------------------------------

    def on_bar(self, bar) -> None:
        pass  # BarStats is tick-driven; bar events not used

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_history(self, tf: str, bars: int = 24) -> list[dict]:
        """Return closed bar history for the given timeframe."""
        return self._bar_stats_calc.get_history(tf, bars)
