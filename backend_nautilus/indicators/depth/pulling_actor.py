"""Exact-price raw-L2 pulling actor; inference only, SCREENING-only."""
from __future__ import annotations

from threading import RLock

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.depth_data import RawL2Snapshot, record_depth_publication
from backend_nautilus.indicators.depth.pulling_detector import RawPullingDetector
from backend_nautilus.indicators.depth.raw_book_tracker import (
    RawBookTracker, _OwnedFloatBook, valid_number,
)
from backend_nautilus.registry.adapter import RegistryAdapter

PULLING_KEYS = (
    'pulling_bid_volume_5m', 'pulling_ask_volume_5m',
    'pulling_bid_count_5m', 'pulling_ask_count_5m', 'pulling_dominant',
    'pulling_significant_last', 'pulling_near_price', 'pulling_zones',
    'pulling_direction_signal',
)


def _book(prices, quantities):
    """Valida arrays paralelos sin perder ni agrupar niveles."""
    if not isinstance(prices, (list, tuple)) or not isinstance(quantities, (list, tuple)):
        raise ValueError('invalid book arrays')
    if not prices or len(prices) != len(quantities):
        raise ValueError('invalid book arrays')
    owned = _OwnedFloatBook.from_arrays(prices, quantities)
    if owned is not None:
        return owned
    book = {}
    for price, quantity in zip(prices, quantities):
        if (not valid_number(price, positive=True) or not valid_number(quantity, positive=True)
                or price in book):
            raise ValueError('invalid book level')
        book[price] = quantity
    return book


class PullingActor(Actor):
    """Consume snapshots y trades serializados usando tiempo del exchange."""

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId, *,
                 max_trades: int = 10000) -> None:
        super().__init__()
        if not isinstance(instrument_id, InstrumentId):
            raise ValueError('instrument_id required')
        self._registry = registry
        self._instrument_id = instrument_id
        self._tracker = RawBookTracker(max_trades=max_trades)
        self._detector = RawPullingDetector()
        self._lock = RLock()

    def on_start(self) -> None:
        self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)
        self.subscribe_trade_ticks(self._instrument_id)

    def on_stop(self) -> None:
        self.unsubscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)
        self.unsubscribe_trade_ticks(self._instrument_id)
        with self._lock:
            self._invalidate()

    def _publish(self, indicators: dict) -> None:
        for key in PULLING_KEYS:
            self._registry.set(key, indicators.get(key))

    def _invalidate(self) -> None:
        self._tracker.reset()
        self._detector.reset()
        self._publish({})

    def on_data(self, data) -> None:
        if not isinstance(data, RawL2Snapshot) or data.instrument_id != self._instrument_id:
            return
        with self._lock:
            try:
                if not all(isinstance(flag, bool) for flag in (data.gap, data.no_data, data.reseed)):
                    raise ValueError('invalid snapshot flags')
                if data.gap or data.no_data or data.reseed:
                    bids, asks = {}, {}
                else:
                    bids = _book(data.bid_prices, data.bid_qtys)
                    asks = _book(data.ask_prices, data.ask_qtys)
                result = self._tracker.process_snapshot(
                    data.ts_event / 1_000_000, bids, asks,
                    gap=data.gap or data.reseed, no_data=data.no_data,
                )
                price = (max(bids) + min(asks)) / 2 if result.status in ('seed', 'ready') else None
                self._detector.update(result, price=price)
                self._publish(self._detector.get_indicators())
                if result.status == 'ready':
                    record_depth_publication(self._registry, "PullingActor")
            except (TypeError, ValueError, OverflowError):
                self._invalidate()

    def on_trade_tick(self, tick: TradeTick) -> None:
        if not isinstance(tick, TradeTick) or tick.instrument_id != self._instrument_id:
            return
        with self._lock:
            try:
                side = {AggressorSide.BUYER: 'buy', AggressorSide.SELLER: 'sell'}.get(tick.aggressor_side)
                if side is None:
                    raise ValueError('unknown aggressor')
                self._tracker.add_trade(tick.ts_event / 1_000_000, float(tick.price), float(tick.size), side)
            except (TypeError, ValueError, OverflowError):
                self._invalidate()
