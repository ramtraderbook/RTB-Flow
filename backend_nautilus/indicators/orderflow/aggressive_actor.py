"""AggressiveOrderTrackerActor — NautilusTrader Actor (NO wall-clock, fidelity critical).

Wall-clock discipline (FR-AG-1):
- NEVER calls time.time() or any wall-clock function.
- All sim-time injection via tick.ts_event:
    - trade["timestamp"] = tick.ts_event // 1_000_000  (ms, for burst window + rolling windows)
    - now_ts_s = tick.ts_event / 1e9                   (seconds, for snapshot/burst/percentile args)
- AggressiveOrderTracker.add_trade reads trade["timestamp"] for burst window timestamps.
  The "timestamp" key in the trade dict MUST be sim-time ms (not wall-clock).
- snapshot_rolling_window, detect_burst, get_percentile_stats, get_all_indicators
  all accept now_ts_s= keyword arg — always pass sim-time.

Subscriptions:
- TradeTick: for add_trade
- BarType 5m, 15m, 1h: for snapshot_rolling_window (matching SNAPSHOT_HISTORY keys)
- 4h and 1D bars are NOT subscribed (aggressive only uses 5m/15m/1h rolling windows)

Published keys (17 flat):
- aggressive_whale_buy_count, aggressive_whale_sell_count
- aggressive_whale_buy_volume, aggressive_whale_sell_volume
- aggressive_large_buy_count, aggressive_large_sell_count
- aggressive_whale_ratio, aggressive_whale_dominance
- aggressive_burst_detected, aggressive_burst_direction
- aggressive_recent_list
- aggressive_rolling_5m, aggressive_rolling_15m, aggressive_rolling_1h
- aggressive_percentile_5m, aggressive_percentile_15m, aggressive_percentile_1h
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick, DataType
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId

from backend_nautilus.indicators.orderflow.aggressive import (
    AggressiveOrderTracker,
    SNAPSHOT_HISTORY,
)
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# Matching master module.py TRADE_PUBLISH_THROTTLE_S = 0.25 (also mirrors
# SweepActor.SWEEP_PUBLISH_THROTTLE_MS). See on_trade_tick for rationale.
AGG_PUBLISH_THROTTLE_MS: int = 250

# Only snapshot TFs (matching SNAPSHOT_HISTORY keys)
_SNAPSHOT_TFS = ("5m", "15m", "1h")

_SNAPSHOT_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m":  (5,  BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h":  (1,  BarAggregation.HOUR),
}


def _make_bar_type_agg(instrument_id: InstrumentId, tf: str) -> BarType:
    step, agg = _SNAPSHOT_BAR_SPEC[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    return BarType(instrument_id, spec)


def _bar_type_to_snapshot_tf(bar_type: BarType) -> str | None:
    spec = bar_type.spec
    for tf, (step, agg) in _SNAPSHOT_BAR_SPEC.items():
        if spec.step == step and spec.aggregation == agg:
            return tf
    return None


# ---------------------------------------------------------------------------
# AggressiveSnapshot
# ---------------------------------------------------------------------------

class AggressiveSnapshot(NautilusData):
    """Snapshot of AggressiveOrderTracker state at bar close."""

    def __new__(
        cls,
        instrument_id: str,
        ts_event: int,
        ts_init: int,
        indicators: dict,
    ) -> "AggressiveSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.indicators = indicators
        return instance

    def __repr__(self) -> str:
        return f"AggressiveSnapshot(ts_event={self.ts_event})"


# ---------------------------------------------------------------------------
# AggressiveOrderTrackerActor
# ---------------------------------------------------------------------------

class AggressiveOrderTrackerActor(Actor):
    """Thin glue between NautilusTrader and AggressiveOrderTracker.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup,
    no daily reset, snapshot cadence is TF-scoped to 5m/15m/1h only.

    Wall-clock discipline: ALL time references use sim-time via tick.ts_event.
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
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._strict_warmup = strict_warmup

        self._agg_tracker = AggressiveOrderTracker()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}

        # Track last sim-time for snapshot/burst calls
        self._last_sim_ts_s: float = 0.0

        # Throttle state — last sim-time ms when we published to registry from
        # a tick. Init to -throttle so the first tick publishes immediately
        # (mirrors SweepActor).
        self._last_publish_ts_ms: int = -AGG_PUBLISH_THROTTLE_MS

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        # Build bar types for snapshot TFs only
        for tf in _SNAPSHOT_TFS:
            self._bar_types[tf] = _make_bar_type_agg(self._instrument_id, tf)

        # Subscribe to trade ticks
        self.subscribe_trade_ticks(self._instrument_id)

        # Subscribe to bars for snapshot TFs only
        for tf, bar_type in self._bar_types.items():
            self.subscribe_bars(bar_type)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Sim-time injection (FR-AG-1, I-1)
        sim_ts_ms = tick.ts_event // 1_000_000          # ms — for trade dict
        sim_ts_s = tick.ts_event / 1e9                  # seconds — for snapshot args

        self._last_sim_ts_s = sim_ts_s

        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade_dict = {
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
            "timestamp": sim_ts_ms,   # sim-time ms (NOT wall-clock)
        }
        self._agg_tracker.add_trade(trade_dict)

        # BEHAVIOR CHANGE (finding #7): publish aggressive keys on a 250ms
        # sim-time throttle from the tick path, mirroring the proven
        # SweepActor pattern and Legacy's module.py TRADE_PUBLISH_THROTTLE_S=0.25.
        # WHY: previously ALL 17 aggressive keys published only at bar close
        # (`on_bar`), so `aggressive_burst_detected` (60s window, advertised in
        # the combinator) was never observed intra-bar. This restores burst
        # resolution + Legacy cadence parity. The bar-close publish is retained;
        # the throttle + bar-close both writing the same keys is harmless
        # (idempotent registry set), exactly as in SweepActor.
        if sim_ts_ms - self._last_publish_ts_ms >= AGG_PUBLISH_THROTTLE_MS:
            self._last_publish_ts_ms = sim_ts_ms
            all_ind = self._agg_tracker.get_all_indicators(now_ts_s=sim_ts_s)
            for key, val in all_ind.items():
                self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_snapshot_tf(bar.bar_type)
        if tf is None:
            return

        # Sim-time injection for snapshot/burst/percentile (FR-AG-1)
        sim_ts_s = bar.ts_event / 1e9

        # D2(b) fix (self-exclusion, consistency with cvd/vpin percentile
        # ranking): rank THIS bar's own activity against the PRIOR history
        # BEFORE appending its own snapshot. snapshot_rolling_window() appends
        # this window's own counts and rebuilds the sorted cache that
        # get_percentile_stats() ranks against; calling it first (old order)
        # made a bar rank against a history set that already contained an
        # entry identical to itself, inflating the ranking denominator by
        # one slot. Get the indicator snapshot FIRST (ranks vs prior-only
        # history), THEN append/rebuild for future bars' ranking. This
        # changes aggressive_percentile_{5m,15m,1h} values — rebuild the
        # Cribado cache.
        all_ind = self._agg_tracker.get_all_indicators(now_ts_s=sim_ts_s)

        # Take rolling window snapshot for this TF (for FUTURE bars' ranking)
        self._agg_tracker.snapshot_rolling_window(tf, now_ts_s=sim_ts_s)

        # Publish flat keys to registry
        for key, val in all_ind.items():
            self._registry.set(key, val)

        # Keep throttle state aligned to bar close (mirror SweepActor) so a
        # tick immediately after the bar does not double-publish redundantly.
        self._last_publish_ts_ms = bar.ts_event // 1_000_000

        snapshot = AggressiveSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            indicators=all_ind,
        )

        # Publish on message bus
        data_type = DataType(AggressiveSnapshot, metadata={"tf": tf})
        self.publish_data(data_type, snapshot)
