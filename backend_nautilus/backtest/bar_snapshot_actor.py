"""Bar-level snapshot actor — captures registry at each 5m bar close."""
from __future__ import annotations

import logging
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarSpecification, BarType
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.cache import snapshot_copy

_log = logging.getLogger(__name__)


class BarSnapshotActor(Actor):
    """Captures registry snapshots at each 5m bar close during replay."""

    def __init__(self, registry: Any, instrument_id: InstrumentId):
        super().__init__()
        self._registry = registry
        spec = BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST)
        self._bar_type_5m = BarType(instrument_id, spec)
        self.snapshots: list[dict] = []

    def on_start(self) -> None:
        self.subscribe_bars(self._bar_type_5m)

    def on_bar(self, bar: Bar) -> None:
        if bar.bar_type != self._bar_type_5m:
            return
        values = {}
        if hasattr(self._registry, '_store'):
            values = snapshot_copy(self._registry._store)

        # FIDELITY (bar-event fix, symmetric to ohlcv_close): override the
        # snapshot's ohlcv_5m_low/high/close with the just-closed bar's own
        # bar.low/high/close BEFORE persisting to cache. Root cause: these
        # registry keys are published per-tick by OHLCVActor.on_trade_tick from
        # the IN-PROGRESS bar; on a boundary-aligned tick (price lands exactly
        # on the 5m boundary, ~2-3% of bars) the calculator has already rolled
        # to bar N+1's single-tick state by the time this on_bar(N) snapshot is
        # captured, so the raw registry values would freeze bar N+1's first
        # tick into the cache instead of bar N's true [low, high, close]
        # (collapsing the wick range the cached exit path checks against).
        # bar.low/high/close come from the same period-bucket max/min/last
        # semantics as OHLCVCalculator (see catalog_helpers.py::bars_from_df)
        # and are timing-independent — overriding here only affects what gets
        # PERSISTED to cache, not the live registry consumed by other actors
        # mid-bar.
        values["ohlcv_5m_low"] = float(bar.low)
        values["ohlcv_5m_high"] = float(bar.high)
        values["ohlcv_5m_close"] = float(bar.close)

        self.snapshots.append({
            "ts_event_ns": bar.ts_event,
            "ts_event_ms": bar.ts_event // 1_000_000,
            "values": values,
        })

    def clear(self) -> None:
        self.snapshots.clear()
