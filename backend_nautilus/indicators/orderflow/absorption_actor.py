"""AbsorptionActor — NautilusTrader Actor for AbsorptionDetector (NO wall-clock, fidelity critical).

Wall-clock discipline:
- AbsorptionDetector has NO time.time() calls — no wall-clock leak risk.
- close_period() is called on_bar with bar.ts_event (sim-time) for reset.
- All 65 keys (13 per TF × 5 TFs) published on_bar.

Klines seed:
- seed_from_klines() is called BEFORE on_start() to pre-populate _history.
- Only klines with open_time STRICTLY BEFORE replay_start_ms are seeded (I-8).
- NO vectorized injection (fast-mode only artifact, omitted as per design).

Subscriptions:
- TradeTick: for add_trade
- BarType 5m, 15m, 1h, 4h, 1D: for close_period + publish

Published keys on_bar (65 flat, all _{tf} suffixed):
- absorption_buy_{tf}, absorption_sell_{tf}
- absorption_percentile_{tf}, absorption_avg_delta_{tf}
- absorption_buy_cluster_{tf}, absorption_sell_cluster_{tf}
- absorption_buy_streak_{tf}, absorption_sell_streak_{tf}
- absorption_buy_count_{tf}, absorption_sell_count_{tf}
- absorption_buy_strength_{tf}, absorption_sell_strength_{tf}
- absorption_active_{tf}

Published keys intrabar on_trade_tick (sim-time throttled, additive):
- absorption_buy_live_{tf}, absorption_sell_live_{tf}
  (same symmetric band as close_period; matches Legacy OrderFlowModule).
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

from backend_nautilus.indicators.orderflow.absorption import AbsorptionDetector
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")

# Intrabar live-publish throttle (sim-time ms). Mirrors FootprintActor: live
# absorption keys are republished at most once per this interval, keyed off the
# trade tick's sim-time (never wall-clock).
ABSORPTION_LIVE_PUBLISH_THROTTLE_MS = 1000

_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m":  (5,  BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h":  (1,  BarAggregation.HOUR),
    "4h":  (4,  BarAggregation.HOUR),
    "1D":  (1,  BarAggregation.DAY),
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
# AbsorptionSnapshot
# ---------------------------------------------------------------------------

class AbsorptionSnapshot(NautilusData):
    """Snapshot of AbsorptionDetector state at bar close."""

    def __new__(
        cls,
        instrument_id: str,
        ts_event: int,
        ts_init: int,
        indicators: dict,
        tf: str,
    ) -> "AbsorptionSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.indicators = indicators
        instance.tf = tf
        return instance

    def __repr__(self) -> str:
        return f"AbsorptionSnapshot(tf={self.tf}, ts_event={self.ts_event})"


# ---------------------------------------------------------------------------
# AbsorptionActor
# ---------------------------------------------------------------------------

class AbsorptionActor(Actor):
    """Thin glue between NautilusTrader and AbsorptionDetector.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup,
    no daily reset. close_period() on bar close. No wall-clock calls.

    Klines seed discipline (I-8):
    - Call seed_history() BEFORE on_start() / replay begins.
    - Only klines closing strictly before replay_start_ms are seeded.
    - Vectorized injection omitted (fast-mode only artifact).

    Wall-clock discipline: AbsorptionDetector has no time.time() — safe.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        data_dir: str | Path = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/data",
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)

        self._calc = AbsorptionDetector()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}
        # Sim-time of the last intrabar live publish (ms). Seeded so the first
        # eligible tick publishes immediately.
        self._last_live_publish_ts_ms = -ABSORPTION_LIVE_PUBLISH_THROTTLE_MS

    # ------------------------------------------------------------------
    # Seed (call before on_start/replay)
    # ------------------------------------------------------------------

    def seed_history(
        self,
        tf: str,
        klines: list[dict],
        replay_start_ms: int,
    ) -> None:
        """Pre-populate history from klines closing STRICTLY before replay_start_ms.

        Klines format expected (each bar):
            - "open_time_ms": bar open time in milliseconds
            - "volume": total base volume (float)
            - "taker_buy_base_vol": taker buy volume (float)
            - "open": open price (float)
            - "close": close price (float)

        Invariant I-8: only klines with open_time_ms STRICTLY before replay_start_ms
        are seeded — prevents double-counting the first bar that replay will close.
        Vectorized injection omitted intentionally (fast-mode only, see design I-9).
        """
        tf_seconds = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}
        bar_duration_ms = tf_seconds.get(tf, 300) * 1000

        filtered = []
        for k in klines:
            open_time_ms = int(k.get("open_time_ms", 0))
            # Only seed bars that close (open_time + duration) <= replay_start_ms
            close_time_ms = open_time_ms + bar_duration_ms
            if close_time_ms > replay_start_ms:
                break  # klines are time-ordered; stop early
            filtered.append({
                "volume": float(k.get("volume", 0.0)),
                "taker_buy_base_vol": float(k.get("taker_buy_base_vol", 0.0)),
                "open": float(k.get("open", 0.0)),
                "close": float(k.get("close", 0.0)),
            })

        if filtered:
            self._calc.seed_from_klines(tf, filtered)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        for tf in _ALL_TFS:
            self._bar_types[tf] = _make_bar_type_agg(self._instrument_id, tf)

        self.subscribe_trade_ticks(self._instrument_id)

        for tf, bar_type in self._bar_types.items():
            self.subscribe_bars(bar_type)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade_dict = {
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
        }
        self._calc.add_trade(trade_dict)

        # Publish intrabar live absorption keys (throttled by sim-time). Legacy
        # publishes these from OrderFlowModule; the canonical Nautilus actor must
        # publish them too, else absorption_*_live_{tf} stay None here and any
        # strategy reading them fails closed (silently dead).
        self._publish_live_indicators(tick.ts_event // 1_000_000)

    def _publish_live_indicators(self, sim_ts_ms: int) -> None:
        """Publish intrabar live absorption keys using sim-time throttling.

        get_current_absorption() returns {} until a TF has >=5 history bars and a
        non-empty active buffer, so early ticks publish nothing (young-bar
        contract). Uses the SAME symmetric price band as close_period().
        """
        if sim_ts_ms - self._last_live_publish_ts_ms < ABSORPTION_LIVE_PUBLISH_THROTTLE_MS:
            return
        self._last_live_publish_ts_ms = sim_ts_ms

        for tf in _ALL_TFS:
            for key, val in self._calc.get_current_absorption(tf).items():
                self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        # Close period and get all indicators (no time needed — no wall-clock)
        self._calc.close_period(tf)
        all_ind = self._calc.get_all_indicators(tf)

        # Publish flat keys to registry
        for key, val in all_ind.items():
            self._registry.set(key, val)

        snapshot = AbsorptionSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            indicators=all_ind,
            tf=tf,
        )

        data_type = DataType(AbsorptionSnapshot, metadata={"tf": tf})
        self.publish_data(data_type, snapshot)
