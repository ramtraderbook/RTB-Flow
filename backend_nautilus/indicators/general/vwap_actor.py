"""VWAPActor — NautilusTrader Actor for VWAPMultiPeriod (NO wall-clock, fidelity critical).

Wall-clock discipline:
- vwap.py:192 has datetime.now() fallback in get_indicators() for now_s.
  This path is dead in Actor: _last_ts_s is always set by update_trade() before
  get_indicators() is called (Actor injects sim-time via trade["timestamp"]).
- vwap.py:134-136 has datetime.now() fallback in update_trade() for 'now'.
  Dead path: Actor always passes trade["timestamp"] > 0 so the ts_ms branch fires.
- HARD GATE test: monkeypatch datetime.now to raise in test_no_wallclock_leak.

Subscriptions:
- TradeTick: update_trade() + throttled get_indicators() publish (250ms sim-time)
- BarType 1D: on_daily_close() with bar OHLCV

Klines seed:
- aggregate_klines_1d() called on_start (I-8: days before replay_start_ms).
- initialize_from_klines() called with full 1D list.
- Sequence: open_period (no-op for VWAP) → seed → subscribe.

Published keys (29 flat):
- vwap_session, vwap_1m, vwap_6m, vwap_1y
- price_vs_vwap_session_pct, price_vs_vwap_1m_pct, price_vs_vwap_6m_pct, price_vs_vwap_1y_pct
- price_above_vwap_session, price_above_vwap_1m, price_above_vwap_6m, price_above_vwap_1y
- vwap_session_position
- vwap_session_1sd_upper, vwap_session_1sd_lower, vwap_session_2sd_upper, vwap_session_2sd_lower
- vwap_session_tap
- vwap_session_1sd_upper_tap, vwap_session_1sd_lower_tap
- vwap_session_2sd_upper_tap, vwap_session_2sd_lower_tap
  (29 keys from get_indicators() — same as master module.py publish loop)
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
from backend_nautilus.indicators.general.vwap import VWAPMultiPeriod
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# Matching master module.py TRADE_PUBLISH_THROTTLE_S = 0.25
VWAP_PUBLISH_THROTTLE_MS: int = 250


def _make_bar_type_1d(instrument_id: InstrumentId) -> BarType:
    spec = BarSpecification(1, BarAggregation.DAY, PriceType.LAST)
    return BarType(instrument_id, spec)


# ---------------------------------------------------------------------------
# VWAPSnapshot
# ---------------------------------------------------------------------------

class VWAPSnapshot(NautilusData):
    """Snapshot of VWAPMultiPeriod state at 1D bar close."""

    def __new__(
        cls,
        instrument_id: str,
        ts_event: int,
        ts_init: int,
        indicators: dict,
    ) -> "VWAPSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.indicators = indicators
        return instance

    def __repr__(self) -> str:
        return f"VWAPSnapshot(ts_event={self.ts_event})"


# ---------------------------------------------------------------------------
# VWAPActor
# ---------------------------------------------------------------------------

class VWAPActor(Actor):
    """Thin glue between NautilusTrader and VWAPMultiPeriod.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup,
    no daily reset (session reset is internal to VWAPMultiPeriod via date comparison).

    Wall-clock discipline (I-A):
    - Always passes trade["timestamp"] > 0 → datetime.now() fallback dead.
    - Always calls get_indicators() with _last_ts_s set → now_s fallback dead.
    - Monkeypatched to raise in HARD GATE test.

    Klines seed (I-8):
    - aggregate_klines_1d() in on_start() with replay_start_ms.
    - Both harness and Actor seed from SAME aggregate_klines_1d output (R1).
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

        self._calc = VWAPMultiPeriod()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_type_1d: BarType | None = None

        # Throttle state — last sim-time ms when we published to registry
        self._last_publish_ts_ms: int = -VWAP_PUBLISH_THROTTLE_MS  # allow first publish immediately

    # ------------------------------------------------------------------
    # Seed (called in on_start)
    # ------------------------------------------------------------------

    def _seed_from_klines(self) -> None:
        """Seed VWAP from 1D klines strictly before replay_start_ms (I-8)."""
        if self._replay_start_ms <= 0:
            return
        klines_1d = aggregate_klines_1d(self._data_dir, self._replay_start_ms)
        if klines_1d:
            self._calc.initialize_from_klines(klines_1d)
            logger.info("VWAPActor: seeded %d 1D klines", len(klines_1d))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._bar_type_1d = _make_bar_type_1d(self._instrument_id)

        # Seed before subscribing
        self._seed_from_klines()

        self.subscribe_trade_ticks(self._instrument_id)
        self.subscribe_bars(self._bar_type_1d)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        sim_ts_ms = tick.ts_event // 1_000_000   # ns → ms

        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade_dict = {
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
            "timestamp": sim_ts_ms,   # sim-time ms — prevents datetime.now() fallback
        }

        self._calc.update_trade(trade_dict)

        # Throttled publish at 250ms sim-time (mirrors master TRADE_PUBLISH_THROTTLE_S=0.25)
        if sim_ts_ms - self._last_publish_ts_ms >= VWAP_PUBLISH_THROTTLE_MS:
            self._last_publish_ts_ms = sim_ts_ms
            all_ind = self._calc.get_indicators()
            for key, val in all_ind.items():
                self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Bar handler — 1D close only
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        # Only process 1D bars
        if self._bar_type_1d is None or bar.bar_type != self._bar_type_1d:
            return

        # Build 1D kline from bar OHLCV (improvement over master: Bar carries OHLC directly)
        kline = {
            "open": float(bar.open),
            "high": float(bar.high),
            "low": float(bar.low),
            "close": float(bar.close),
            "volume": float(bar.volume),
        }
        self._calc.on_daily_close(kline)
        # A carried zero-volume bar can precede this engine's first trade.
        # Keep the real daily bar but publish no synthetic price or sim-time.
        if self._calc._last_ts_s <= 0 and kline["volume"] == 0:
            return

        # Publish final state after daily close
        all_ind = self._calc.get_indicators()
        for key, val in all_ind.items():
            self._registry.set(key, val)

        # Update publish throttle to bar close time
        sim_ts_ms = bar.ts_event // 1_000_000
        self._last_publish_ts_ms = sim_ts_ms

        snapshot = VWAPSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            indicators=all_ind,
        )
        data_type = DataType(VWAPSnapshot)
        self.publish_data(data_type, snapshot)
