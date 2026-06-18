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
        self.snapshots.append({
            "ts_event_ns": bar.ts_event,
            "ts_event_ms": bar.ts_event // 1_000_000,
            "values": values,
        })

    def clear(self) -> None:
        self.snapshots.clear()
