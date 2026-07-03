"""Nautilus actor for the intrabar trade-velocity z-score (Track A, PR1).

Thin Nautilus seam mirroring `AggTradeOrderFlowExtrasActor`'s structure:
extends `Actor` directly (subscribes to TradeTick), NOT `BaseAccumulatorActor`
— no bar subscriptions, no klines warmup. Event-driven and self-contained:
no upstream actor dependency (unlike `FlowEmaActor`, which consumes
`DeltaSnapshot`).

Sim-time only: feeds each trade's `tick.ts_event` (nanoseconds) straight into
`TradeVelocityCalculator.add_trade()`. Never reads wall-clock time.

Guards out synthetic `NATIVE-CLOSE-*` ticks (reduce-only bracket exit fills
injected by the native intrabar exit machinery) — those are execution
plumbing, not market activity, mirroring `FootprintActor`/`ImbalanceActor`.
"""
from __future__ import annotations

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.orderflow.trade_velocity import TradeVelocityCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"


class TradeVelocityActor(Actor):
    """Publishes `trade_velocity_rate`/`trade_velocity_z`/`trade_velocity_bucket_count`."""

    def __init__(self, registry: RegistryAdapter) -> None:
        super().__init__()
        self._registry = registry
        self._calc = TradeVelocityCalculator()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)

    def on_start(self) -> None:
        self.subscribe_trade_ticks(self._instrument_id)

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Synthetic close ticks are injected only to let Nautilus match a
        # reduce-only native smoke close. They are execution plumbing, not
        # market activity — do not feed them into TradeVelocityCalculator.
        if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
            return

        result = self._calc.add_trade(tick.ts_event)
        if result is None:
            return

        for key, value in result.items():
            self._registry.set(key, value)
