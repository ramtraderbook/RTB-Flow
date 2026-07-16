"""TrappedActor — NautilusTrader Actor for TrappedTraderDetector (wall-clock patched, fidelity critical).

Wall-clock discipline (wall-clock leak at trapped.py snapshot_window):
- TrappedTraderDetector.snapshot_window() has NO time.time() fallback — a
  missing now_ts_s raises MissingSimTimeError (fail-loud, not fail-silent).
- Actor ALWAYS passes sim-time via now_ts_s=bar.ts_event/1e9 — the raise path
  is dead code in normal operation, exercised only if wiring is broken.
- Monkeypatch test (time.time→raise) over ≥36h confirms no leak.

Subscriptions:
- TradeTick: for add_trade
- BarType 5m, 15m, 1h, 4h, 1D: for close_period + snapshot_window (5m/15m/1h only) + publish

Published keys (80 flat, all _{tf} suffixed, 16 per TF × 5 TFs):
- trapped_longs_active_{tf}, trapped_longs_count_{tf}, trapped_longs_volume_{tf}
- trapped_longs_zones_{tf}, trapped_longs_nearest_{tf}
- trapped_shorts_active_{tf}, trapped_shorts_count_{tf}, trapped_shorts_volume_{tf}
- trapped_shorts_zones_{tf}, trapped_shorts_nearest_{tf}
- trapped_longs_count_pct_{tf}, trapped_shorts_count_pct_{tf}
- trapped_volume_pct_{tf}, trapped_severity_{tf}
- trapped_dominant_{tf}, trapped_max_loss_pct_{tf}
(16 keys listed above, verified against get_all_indicators() — 16 × 5 = 80 total)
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

from backend_nautilus.indicators.orderflow.trapped import TrappedTraderDetector
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")
_SNAPSHOT_TFS = ("5m", "15m", "1h")  # matching TRAPPED_SNAPSHOT_HISTORY keys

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
# TrappedSnapshot
# ---------------------------------------------------------------------------

class TrappedSnapshot(NautilusData):
    """Snapshot of TrappedTraderDetector state at bar close."""

    def __new__(
        cls,
        instrument_id: str,
        ts_event: int,
        ts_init: int,
        indicators: dict,
        tf: str,
    ) -> "TrappedSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.indicators = indicators
        instance.tf = tf
        return instance

    def __repr__(self) -> str:
        return f"TrappedSnapshot(tf={self.tf}, ts_event={self.ts_event})"


# ---------------------------------------------------------------------------
# TrappedActor
# ---------------------------------------------------------------------------

class TrappedActor(Actor):
    """Thin glue between NautilusTrader and TrappedTraderDetector.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup,
    no daily reset. close_period() on bar close. Bar_index aging used.

    Wall-clock discipline (FR-TR-1):
    - snapshot_window() raises MissingSimTimeError on now_ts_s=None — no
      time.time() fallback exists. The Actor always injects sim-time so this
      raise path is never hit in normal operation.
    - sim_ts_s = bar.ts_event / 1e9 passed to snapshot_window(now_ts_s=sim_ts_s).
    - Monkeypatch test (time.time→raise) over ≥36h confirms no leak.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths, WU-R2-FIX2): derivado de la raiz del
        # repo (no hardcodeado al clon de un desarrollador especifico) —
        # orderflow -> indicators -> backend_nautilus -> repo. Siempre
        # sobreescrito por los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)

        self._calc = TrappedTraderDetector()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}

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

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        # Sim-time injection (FR-TR-1) — fixes trapped:188 wall-clock leak
        sim_ts_s = bar.ts_event / 1e9

        # Close period (updates bar_index, vol_map, aging)
        self._calc.close_period(tf)

        # Snapshot window for percentile history — inject sim-time always so
        # the None-arg MissingSimTimeError raise path is never hit here
        # (monkeypatch tests confirm no wall-clock read anywhere in this path)
        if tf in _SNAPSHOT_TFS:
            self._calc.snapshot_window(tf, now_ts_s=sim_ts_s)

        # Get all indicators
        all_ind = self._calc.get_all_indicators(tf)

        # Publish flat keys to registry
        for key, val in all_ind.items():
            self._registry.set(key, val)

        snapshot = TrappedSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            indicators=all_ind,
            tf=tf,
        )

        data_type = DataType(TrappedSnapshot, metadata={"tf": tf})
        self.publish_data(data_type, snapshot)
