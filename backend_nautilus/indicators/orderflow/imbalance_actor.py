"""ImbalanceActor — NautilusTrader Actor for ImbalanceCalculator (NO wall-clock, fidelity critical).

Wall-clock discipline:
- ImbalanceCalculator has NO time.time() calls — no wall-clock leak risk.
- close_period() is called on_bar with bar.ts_event (sim-time) for reset.
- All 80 keys (16 per TF × 5 TFs) published on_bar.
- Intra-bar live keys use sim-time throttling only (tick.ts_event). The
  throttle mechanism mirrors FootprintActor._publish_live_indicators()
  exactly (same constant value, init pattern, ts_event // 1_000_000
  conversion, and `<` guard) — no time.time()/monotonic(). TF-scoping and
  tick-admission otherwise differ between the two actors.

Subscriptions:
- TradeTick: for add_trade + intrabar live publish
- BarType 5m, 15m, 1h, 4h, 1D: for close_period + publish

Published keys (80 flat, all _{tf} suffixed):
- imbalance_buy_count_{tf}, imbalance_sell_count_{tf}
- imbalance_buy_percentile_{tf}, imbalance_sell_percentile_{tf}
- imbalance_buy_zones_{tf}, imbalance_sell_zones_{tf}
- imbalance_stacked_buy_{tf}, imbalance_stacked_sell_{tf}
- imbalance_stacked_buy_count_{tf}, imbalance_stacked_sell_count_{tf}
- imbalance_stacked_buy_zone_{tf}, imbalance_stacked_sell_zone_{tf}
- imbalance_dominant_{tf}, imbalance_diagonal_buy_{tf}, imbalance_diagonal_sell_{tf}
- imbalance_trend_{tf}

Published keys (intrabar live — 7 per TF × 5 TFs = 35 flat keys, all _live_{tf}
suffixed; published on a 1s sim-time throttle from on_trade_tick; requires >=5
active bins per TF, otherwise ImbalanceCalculator.get_current_indicators returns {}):
- imbalance_stacked_buy_live_{tf}, imbalance_stacked_sell_live_{tf}
- imbalance_stacked_buy_zone_live_{tf}, imbalance_stacked_sell_zone_live_{tf}
- imbalance_dominant_live_{tf}
- imbalance_diagonal_buy_live_{tf}, imbalance_diagonal_sell_live_{tf}
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Iterable, Sequence

from nautilus_trader.common.actor import Actor
from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick, DataType
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId

from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator
from backend_nautilus.indicators.orderflow.imbalance_warmup import (
    ImbalanceWarmupResult,
    warm_imbalance_from_aggtrades,
)
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")
IMBALANCE_LIVE_PUBLISH_THROTTLE_MS = 1000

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
# ImbalanceSnapshot
# ---------------------------------------------------------------------------

class ImbalanceSnapshot(NautilusData):
    """Snapshot of ImbalanceCalculator state at bar close."""

    def __new__(
        cls,
        instrument_id: str,
        ts_event: int,
        ts_init: int,
        indicators: dict,
        tf: str,
    ) -> "ImbalanceSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.indicators = indicators
        instance.tf = tf
        return instance

    def __repr__(self) -> str:
        return f"ImbalanceSnapshot(tf={self.tf}, ts_event={self.ts_event})"


# ---------------------------------------------------------------------------
# ImbalanceActor
# ---------------------------------------------------------------------------

class ImbalanceActor(Actor):
    """Thin glue between NautilusTrader and ImbalanceCalculator.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup,
    no daily reset. close_period() on bar close. No wall-clock calls.

    Wall-clock discipline: ImbalanceCalculator has no time.time() — safe.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths, WU-R2-FIX2): derivado de la raiz del
        # repo (no hardcodeado al clon de un desarrollador especifico) —
        # orderflow -> indicators -> backend_nautilus -> repo. Siempre
        # sobreescrito por los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        imbalance_warmup_trades: Iterable[dict] | None = None,
        replay_start_ms: int = 0,
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)

        self._calc = ImbalanceCalculator()
        self._imbalance_warmup_result: ImbalanceWarmupResult | None = None
        if imbalance_warmup_trades is not None:
            self.seed_from_aggtrades(
                imbalance_warmup_trades,
                replay_start_ms=replay_start_ms,
            )
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}
        self._last_live_publish_ts_ms = -IMBALANCE_LIVE_PUBLISH_THROTTLE_MS

    def seed_from_aggtrades(
        self,
        trades: Iterable[dict],
        *,
        replay_start_ms: int,
        timeframes: Sequence[str] = _ALL_TFS,
    ) -> ImbalanceWarmupResult:
        """Warm calculator history from prior aggTrades without kline approximation."""
        result = warm_imbalance_from_aggtrades(
            trades,
            replay_start_ms=replay_start_ms,
            timeframes=timeframes,
        )
        self._calc = result.calculator
        self._imbalance_warmup_result = result
        return result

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
        # Synthetic close ticks are injected only to let Nautilus match a
        # reduce-only native smoke close. They are execution plumbing, not market
        # footprint data, and can arrive after bar actors advanced their active
        # periods. Do not feed them into ImbalanceCalculator.
        if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
            return

        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade_dict = {
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
        }
        self._calc.add_trade(trade_dict)

        sim_ts_ms = tick.ts_event // 1_000_000   # ns → ms
        self._publish_live_indicators(sim_ts_ms)

    def _publish_live_indicators(self, sim_ts_ms: int) -> None:
        """Publish intrabar live imbalance keys using sim-time throttling.

        The throttle mechanism (constant, init sign, ts_event//1_000_000
        conversion, `<` guard) mirrors FootprintActor._publish_live_indicators()
        exactly — sim-time only, no wall-clock. TF-scoping and tick-admission
        are not identical between the two actors. get_current_indicators
        returns {} if a TF has <5 active bins, so nothing is published for
        that TF yet.
        """
        if sim_ts_ms - self._last_live_publish_ts_ms < IMBALANCE_LIVE_PUBLISH_THROTTLE_MS:
            return
        self._last_live_publish_ts_ms = sim_ts_ms

        for tf in _ALL_TFS:
            for key, val in self._calc.get_current_indicators(tf).items():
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

        snapshot = ImbalanceSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            indicators=all_ind,
            tf=tf,
        )

        data_type = DataType(ImbalanceSnapshot, metadata={"tf": tf})
        self.publish_data(data_type, snapshot)
