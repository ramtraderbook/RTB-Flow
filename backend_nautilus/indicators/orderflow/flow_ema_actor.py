"""FlowEmaActor — bar-close EMA of `delta_{tf}`, published as `flow_ema_{tf}`.

Thin Nautilus seam mirroring `AggTradeOrderFlowExtrasActor`'s structure:
extends `Actor` directly (NOT `BaseAccumulatorActor` — no klines warmup of
its own, no bar/tick subscriptions). Consumes `DeltaSnapshot` events on the
message bus (FR-CF-1 pub/sub), one subscription per timeframe via
`subscribe_data(..., instrument_id=instrument_id)`, matching
`DeltaActor`'s publish-side `DataType(DeltaSnapshot, metadata={"tf": tf})`.

Does NOT read the registry for its input — reads `delta_{tf}` straight off
each `DeltaSnapshot.indicators` dict on bar close. Sim-time only, from
`snapshot.ts_event` (never wall-clock; there is no throttle/timer state in
this actor to leak wall-clock in the first place).

No daily reset: Flow EMA is a continuous smoothing/trend indicator, unlike
`DeltaCalculator`'s session-scoped accumulator. This actor never calls
`_schedule_daily_reset()` (it does not extend `BaseAccumulatorActor`), so it
inherits no reset by construction (Track A, flow-ema-indicator proposal,
decision #2).

Bar-close only (decision #4): no `flow_ema_slope_{tf}`, no intrabar/
live-partial EMA in this first slice.
"""
from __future__ import annotations

import logging
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.orderflow.delta import TIMEFRAMES
from backend_nautilus.indicators.orderflow.delta_actor import DeltaSnapshot
from backend_nautilus.indicators.orderflow.flow_ema import FlowEmaCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)


class FlowEmaActor(Actor):
    """Thin Nautilus seam: EMA-smooths `delta_{tf}` on each DeltaSnapshot."""

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId) -> None:
        super().__init__()
        self._registry = registry
        self._instrument_id = instrument_id
        self._calc = FlowEmaCalculator()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        for tf in TIMEFRAMES:
            self.subscribe_data(
                DataType(DeltaSnapshot, metadata={"tf": tf}),
                instrument_id=self._instrument_id,
            )

    # ------------------------------------------------------------------
    # Data handler
    # ------------------------------------------------------------------

    def on_data(self, data: Any) -> None:
        if not isinstance(data, DeltaSnapshot):
            return

        tf = data.timeframe
        delta_value = data.indicators.get(f"delta_{tf}")
        if delta_value is None:
            return

        ema_value = self._calc.update(tf, delta_value)
        self._registry.set(f"flow_ema_{tf}", ema_value)
