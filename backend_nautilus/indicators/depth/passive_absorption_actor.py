"""Absorción pasiva raw-L2, todavía sin registro en Replay."""
from __future__ import annotations

from threading import RLock

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend.indicators.depth.absorption_passive import (
    ABSORPTION_MIN_TRADE_VOL, ABSORPTION_WINDOW, AbsorbedLevel, PassiveAbsorptionDetector,
)
from backend_nautilus.data.depth_data import RawL2Snapshot, record_depth_publication
from backend_nautilus.indicators.depth.pulling_actor import _book
from backend_nautilus.indicators.depth.raw_book_tracker import RawBookTracker, _OwnedFloatBook
from backend_nautilus.registry.adapter import RegistryAdapter

KEYS = ('passive_absorption_active', 'passive_absorption_levels',
        'passive_absorption_volume_bid', 'passive_absorption_volume_ask',
        'passive_absorption_direction')


class PassiveAbsorptionActor(Actor):
    """Correlaciona por precio/lado sin cambiar las claves SAT existentes."""

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId, *,
                 max_trades: int = 10000) -> None:
        super().__init__()
        if not isinstance(instrument_id, InstrumentId):
            raise ValueError('instrument_id required')
        self._registry = registry
        self._instrument_id = instrument_id
        self._tracker = RawBookTracker(max_trades=max_trades)
        self._detector = PassiveAbsorptionDetector()
        self._lock = RLock()

    def on_start(self) -> None:
        self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)
        self.subscribe_trade_ticks(self._instrument_id)

    def on_stop(self) -> None:
        self.unsubscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)
        self.unsubscribe_trade_ticks(self._instrument_id)
        with self._lock:
            self._reset()

    def _publish(self, values: dict) -> None:
        for key in KEYS:
            self._registry.set(key, values.get(key))

    def _reset(self) -> None:
        self._tracker.reset()
        self._detector = PassiveAbsorptionDetector()
        self._publish({})

    def on_trade_tick(self, tick: TradeTick) -> None:
        if not isinstance(tick, TradeTick) or tick.instrument_id != self._instrument_id:
            return
        with self._lock:
            try:
                side = {AggressorSide.BUYER: 'buy', AggressorSide.SELLER: 'sell'}.get(tick.aggressor_side)
                if side is None:
                    raise ValueError('unknown aggressor')
                self._tracker.add_trade(tick.ts_event / 1_000_000,
                                        float(tick.price), float(tick.size), side)
            except (TypeError, ValueError, OverflowError):
                self._reset()

    def on_data(self, data: object) -> None:
        if not isinstance(data, RawL2Snapshot) or data.instrument_id != self._instrument_id:
            return
        with self._lock:
            try:
                if not all(isinstance(flag, bool) for flag in (data.gap, data.no_data, data.reseed)):
                    raise ValueError('invalid snapshot flags')
                if data.gap or data.no_data or data.reseed:
                    self._reset()
                    return
                # El tracker conserva estos mapas nuevos; el detector solo los lee.
                bids = (_OwnedFloatBook.from_arrays(data.bid_prices, data.bid_qtys)
                        or _book(data.bid_prices, data.bid_qtys))
                asks = (_OwnedFloatBook.from_arrays(data.ask_prices, data.ask_qtys)
                        or _book(data.ask_prices, data.ask_qtys))
                result = self._tracker.process_snapshot(data.ts_event / 1_000_000, bids, asks)
                if result.status == 'seed':
                    self._publish({})
                    return
                if result.status != 'ready':
                    self._reset()
                    return
                now = result.timestamp_ms / 1000
                levels = self._detector._tracked_levels
                for change in result.changes:
                    if change.qty_after <= 0 or change.trade_volume < ABSORPTION_MIN_TRADE_VOL:
                        continue
                    key = f'{change.side}:{change.price}'
                    if key not in levels:
                        levels[key] = AbsorbedLevel(change.price, change.side,
                                                   change.qty_before or change.qty_after, now)
                    level = levels[key]
                    level.current_qty = change.qty_after
                    level.trade_volume += change.trade_volume
                    level.last_updated = now
                for key, level in list(levels.items()):
                    if now - level.last_updated > ABSORPTION_WINDOW:
                        del levels[key]
                self._detector._calculate_indicators(bids, asks, now)
                self._publish(self._detector.get_indicators())
                record_depth_publication(self._registry, "PassiveAbsorptionActor")
            except (TypeError, ValueError, OverflowError):
                self._reset()
