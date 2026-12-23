"""Observaciones experimentales de spoofing sobre L2, sin promoción habilitada."""
from __future__ import annotations

from threading import RLock
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend.indicators.depth.spoofing import (
    SPOOFING_DISAPPEAR_RATIO, SPOOFING_MAX_DURATION, SPOOFING_NEAR_DISTANCE,
    SPOOFING_QTY_MIN, SpoofingDetector, SpoofingEvent,
)
from backend_nautilus.data.depth_data import RawL2Snapshot, record_depth_publication
from backend_nautilus.indicators.depth.pulling_actor import _book
from backend_nautilus.indicators.depth.raw_book_tracker import RawBookTracker, SnapshotResult
from backend_nautilus.indicators.depth.raw_wall_tracker import RawWall, RawWallTracker
from backend_nautilus.registry.adapter import RegistryAdapter

KEYS = ('spoofing_detected', 'spoofing_last', 'spoofing_count_5m',
        'spoofing_bid_count_5m', 'spoofing_ask_count_5m',
        'spoofing_direction', 'spoofing_zones', 'spoofing_recent')


class SpoofingActor(Actor):
    """Procesa snapshots y trades serializados con tiempo del exchange."""

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId, *,
                 max_trades: int = 10000) -> None:
        super().__init__()
        if not isinstance(instrument_id, InstrumentId):
            raise ValueError('instrument_id required')
        self._registry = registry
        self._instrument_id = instrument_id
        self._book_tracker = RawBookTracker(max_trades=max_trades)
        self._wall_tracker = RawWallTracker()
        self._detector = SpoofingDetector(None)
        self._candidates: dict[tuple[str, float], dict[str, Any]] = {}
        self._wall_keys: set[tuple[str, float]] = set()
        self._lock = RLock()

    def on_start(self) -> None:
        self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)
        self.subscribe_trade_ticks(self._instrument_id)

    def on_stop(self) -> None:
        self.unsubscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)
        self.unsubscribe_trade_ticks(self._instrument_id)
        with self._lock:
            self._reset()

    def _publish(self, values: dict[str, Any]) -> None:
        for key in KEYS:
            self._registry.set(key, values.get(key))

    def _reset(self) -> None:
        self._book_tracker.reset()
        self._wall_tracker.reset()
        self._detector = SpoofingDetector(None)
        self._candidates.clear()
        self._wall_keys.clear()
        self._publish({})

    def on_trade_tick(self, tick: TradeTick) -> None:
        if not isinstance(tick, TradeTick) or tick.instrument_id != self._instrument_id:
            return
        with self._lock:
            try:
                side = {AggressorSide.BUYER: 'buy', AggressorSide.SELLER: 'sell'}.get(tick.aggressor_side)
                if side is None:
                    raise ValueError('unknown aggressor')
                self._book_tracker.add_trade(tick.ts_event / 1_000_000,
                                             float(tick.price), float(tick.size), side)
            except (TypeError, ValueError, OverflowError):
                self._reset()

    def on_data(self, data: Any) -> None:
        if not isinstance(data, RawL2Snapshot) or data.instrument_id != self._instrument_id:
            return
        with self._lock:
            try:
                if not all(isinstance(flag, bool) for flag in (data.gap, data.no_data, data.reseed)):
                    raise ValueError('invalid snapshot flags')
                if data.gap or data.no_data or data.reseed:
                    self._reset()
                    return
                bids = _book(data.bid_prices, data.bid_qtys)
                asks = _book(data.ask_prices, data.ask_qtys)
                stamp = data.ts_event / 1_000_000
                changes = self._book_tracker.process_snapshot(stamp, bids, asks)
                if changes.status not in ('seed', 'ready'):
                    self._reset()
                    return
                walls = self._wall_tracker.update(stamp, bids, asks)
                if walls.status not in ('seed', 'ready'):
                    self._reset()
                    return
                self._update(walls.walls, changes, bids, asks, stamp / 1000)
                self._publish(self._detector.get_indicators() if changes.status == 'ready' else {})
                if changes.status == 'ready':
                    record_depth_publication(self._registry, "SpoofingActor")
            except (TypeError, ValueError, OverflowError):
                self._reset()

    def _update(self, walls: tuple[RawWall, ...], changes: SnapshotResult,
                bids: dict[float, float], asks: dict[float, float], now: float) -> None:
        mid = (max(bids) + min(asks)) / 2
        by_level = {(ch.side, ch.price): ch for ch in changes.changes}
        books = {'bid': bids, 'ask': asks}
        for key, info in list(self._candidates.items()):
            side, price = key
            info['min_distance'] = min(info['min_distance'], abs(price - mid))
            change = by_level.get(key)
            if change is not None and change.qty_delta < 0:
                # No contar ejecuciones anteriores como retirada posterior.
                info['executed'] += min(-change.qty_delta, change.trade_volume)
            reduction = info['qty'] - books[side].get(price, 0.0)
            if reduction > info['qty'] * SPOOFING_DISAPPEAR_RATIO:
                withdrawn = reduction - info['executed']
                duration = now - info['first_seen']
                if (withdrawn > info['qty'] * SPOOFING_DISAPPEAR_RATIO
                        and change is not None and change.change_type != 'EXECUTION'
                        and duration <= SPOOFING_MAX_DURATION
                        and info['min_distance'] <= SPOOFING_NEAR_DISTANCE):
                    self._detector._history.append(SpoofingEvent(
                        price, side, info['qty'], duration, info['min_distance'],
                        'BULLISH' if side == 'ask' else 'BEARISH', now,
                    ))
                # Una caída ejecutada no puede reaparecer como señal después.
                del self._candidates[key]
            elif now - info['first_seen'] > SPOOFING_MAX_DURATION * 2:
                del self._candidates[key]
        for wall in walls:
            key = (wall.side, wall.price)
            if (key not in self._candidates and key not in self._wall_keys
                    and wall.qty >= SPOOFING_QTY_MIN):
                self._candidates[key] = {
                    'qty': wall.qty, 'first_seen': wall.first_seen_ms / 1000,
                    'min_distance': abs(wall.price - mid), 'executed': 0.0,
                }
        self._wall_keys = {(wall.side, wall.price) for wall in walls}
        self._detector._calculate_indicators(now)
