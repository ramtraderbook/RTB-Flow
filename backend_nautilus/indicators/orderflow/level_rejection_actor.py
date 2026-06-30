"""LevelRejectionActor — NautilusTrader Actor wrapping LevelRejectionCalculator.

Fase 2 Lote 5: ports LevelRejectionCalculator from master to Nautilus Actor.
This is the FIRST cross-reading indicator — it consumes output from other Actors
via the shared RegistryAdapter.

Design (replica of _update_level_rejection_levels + _update_realtime_indicators):
- On 1h/4h bar close: read footprint keys + naked_vpoc_nearest + vwap_session from
  RegistryAdapter, call set_reference_levels() + set_vwap() on the calc.
- Per trade tick (throttle ~5s sim-time): call add_trade() + update(price, ts_s, False).
- Publish 6 keys from get_indicators() to RegistryAdapter.

Cross-read ordering:
- FootprintActor + VWAPActor must be registered BEFORE LevelRejectionActor in the
  Nautilus node, so they publish to the shared RegistryAdapter before this actor reads.
- In backtest single-thread, this ordering is deterministic.

Wall-clock discipline:
- Throttle uses sim-time from trade tick (tick.ts_event / 1e9).
- No time.time() / datetime.now() anywhere.

Published keys (6 flat):
  level_rejection_long       bool   — rebote alcista confirmado
  level_rejection_short      bool   — rechazo bajista confirmado
  level_rejection_level      float  — precio del nivel que generó el rechazo
  level_rejection_type       str    — "VPOC"|"VAH"|"VAL"|"NAKED_VPOC"|"VWAP"
  level_rejection_watching   bool   — ventana de observación activa
  level_rejection_watch_type str    — tipo de nivel siendo observado
"""
from __future__ import annotations

import logging
from pathlib import Path

from nautilus_trader.model.data import Bar, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
    INSTRUMENT_ID_STR,
)
from backend_nautilus.indicators.orderflow.level_rejection import LevelRejectionCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

# Throttle for update() calls: ~5s sim-time (matches master TRADE_PUBLISH_THROTTLE_S × 20)
# Master calls _update_realtime_indicators ~every 5 trades at 0.25s = ~1.25s, but
# level_rejection.update() is called every TRADE_PUBLISH_THROTTLE_S (0.25s) in master.
# For simplicity in backtest single-thread, we throttle at 5s sim-time to match spec.
LR_UPDATE_THROTTLE_S: float = 5.0

# TFs for which we rebuild reference levels on bar close (matches module.py: "1h" and "4h")
_LEVEL_TFS = ("1h", "4h")


def _publish_with_timeframe_aliases(registry: RegistryAdapter, indicators: dict[str, object]) -> None:
    for key, val in indicators.items():
        registry.set(key, val)
        for tf in TIMEFRAMES:
            registry.set(f"{key}_{tf}", val)


class LevelRejectionActor(BaseAccumulatorActor):
    """Thin glue between NautilusTrader and LevelRejectionCalculator.

    Cross-read recipe (replica of module.py:_update_level_rejection_levels):
    On 1h or 4h bar close:
        for tf in ("1h", "4h"):
            read footprint_vpoc_{tf}, footprint_vah_{tf}, footprint_val_{tf}
            read naked_vpoc_nearest_above_{tf}, naked_vpoc_nearest_below_{tf}
            -> set_reference_levels(levels)
        read vwap_session
        -> set_vwap(vwap)

    Per trade tick (throttled at LR_UPDATE_THROTTLE_S sim-time):
        add_trade(trade_dict)
        update(price, now_ts_s, passive_absorbed=False)
        publish 6 keys from get_indicators()

    passive_absorbed is always False in Fase 2 (depth = Fase 5).
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        data_dir: str | Path = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/data",
        strict_warmup: bool = False,
    ) -> None:
        super().__init__(
            registry=registry,
            data_dir=data_dir,
            strict_warmup=strict_warmup,
            tfs=list(TIMEFRAMES.keys()),
            enable_daily_reset=False,
        )
        self._calc = LevelRejectionCalculator()

        # Throttle state for update() calls — sim-time in seconds
        self._last_update_ts_s: float = -LR_UPDATE_THROTTLE_S  # allow first call immediately

        # Last trade price (for throttled update)
        self._last_price: float = 0.0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._setup_bar_types()
        self._subscribe_all()
        self._seed_all()

    def _seed_all(self) -> None:
        """No warmup needed — LevelRejection is tick-driven with registry cross-read."""
        for tf in self._tfs:
            self._is_warmed_up[tf] = True

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        """Process each trade: accumulate micro-delta, throttled update + publish."""
        sim_ts_ms = tick.ts_event // 1_000_000
        sim_ts_s = tick.ts_event / 1e9

        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        price = float(tick.price)
        qty = float(tick.size)

        trade_dict = {
            "price": price,
            "quantity": qty,
            "is_buyer_maker": is_buyer_maker,
            "timestamp_ms": sim_ts_ms,
        }

        # add_trade() accumulates micro-delta (only if watching — O(1) otherwise)
        self._calc.add_trade(trade_dict)

        self._last_price = price

        # Throttled update + publish (~5s sim-time)
        if sim_ts_s - self._last_update_ts_s >= LR_UPDATE_THROTTLE_S:
            self._last_update_ts_s = sim_ts_s

            # passive_absorbed always False (Fase 5 depth not yet ported)
            self._calc.update(price, sim_ts_s, passive_absorbed=False)

            # Publish 6 keys
            _publish_with_timeframe_aliases(self._registry, self._calc.get_indicators())

    # ------------------------------------------------------------------
    # Bar close handler — rebuild reference levels on 1h/4h close
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        """On 1h or 4h bar close: cross-read registry and update reference levels."""
        tf = self._tf_from_bar(bar)
        if tf is None:
            return

        if tf not in _LEVEL_TFS:
            return

        # Replica of _update_level_rejection_levels(tf) from module.py:587-620
        # Build levels from BOTH 1h and 4h (matches master — updates both on any TF close)
        for level_tf in _LEVEL_TFS:
            levels: list[dict] = []

            for level_type, key in (
                ("VPOC", f"footprint_vpoc_{level_tf}"),
                ("VAH",  f"footprint_vah_{level_tf}"),
                ("VAL",  f"footprint_val_{level_tf}"),
            ):
                price = self._registry.get(key)
                if price and float(price) > 0:
                    levels.append({"price": float(price), "type": level_type})

            # Naked VPOCs (published by FootprintActor on bar close)
            for side in ("above", "below"):
                price = self._registry.get(f"naked_vpoc_nearest_{side}_{level_tf}")
                if price and float(price) > 0:
                    levels.append({"price": float(price), "type": "NAKED_VPOC"})

            if levels:
                self._calc.set_reference_levels(levels)

        # VWAP de sesión (published by VWAPActor — general module)
        vwap = self._registry.get("vwap_session")
        if vwap and float(vwap) > 0:
            self._calc.set_vwap(float(vwap))

        # After updating levels, run an immediate update if we have a valid price
        if self._last_price > 0:
            sim_ts_s = bar.ts_event / 1e9
            self._calc.update(self._last_price, sim_ts_s, passive_absorbed=False)
            self._last_update_ts_s = sim_ts_s

            # Publish 6 keys
            _publish_with_timeframe_aliases(self._registry, self._calc.get_indicators())
