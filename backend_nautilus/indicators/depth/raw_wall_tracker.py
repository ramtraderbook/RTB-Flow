"""Exact-price wall tracking on trusted full books and exchange time."""
from __future__ import annotations

import statistics
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Literal

from backend.indicators.depth.walls import (
    WALL_REAPPEAR_WINDOW, WALL_THRESHOLD_ABS, WALL_THRESHOLD_SIGMA,
)
from backend_nautilus.indicators.depth.raw_book_tracker import valid_number, _OwnedFloatBook

Side = Literal['bid', 'ask']
Status = Literal['seed', 'ready', 'gap', 'no_data', 'invalid']


@dataclass(frozen=True)
class RawWall:
    side: Side
    price: float
    qty: float
    first_seen_ms: float
    last_seen_ms: float
    peak_qty: float

    @property
    def lifetime_ms(self) -> float:
        return self.last_seen_ms - self.first_seen_ms


@dataclass(frozen=True)
class RemovedWall:
    wall: RawWall
    removed_at_ms: float

    @property
    def side(self) -> Side:
        return self.wall.side

    @property
    def price(self) -> float:
        return self.wall.price


@dataclass(frozen=True)
class WallResult:
    status: Status
    walls: tuple[RawWall, ...] = ()
    removed: tuple[RemovedWall, ...] = ()


class RawWallTracker:
    """Rastrea niveles exactos; un gap invalida toda la continuidad."""

    def __init__(self, max_history: int = 200) -> None:
        if not isinstance(max_history, int) or isinstance(max_history, bool) or max_history <= 0:
            raise ValueError('max_history must be a positive integer')
        self._max_history = max_history
        self._history: deque[RemovedWall] = deque(maxlen=max_history)
        self.reset()

    def reset(self) -> None:
        self._walls: dict[tuple[Side, float], RawWall] = {}
        self._recent: OrderedDict[tuple[Side, float], float] = OrderedDict()
        self._history.clear()
        self._timestamp: float | None = None

    @property
    def history(self) -> tuple[RemovedWall, ...]:
        return tuple(self._history)

    def update(self, timestamp_ms: float, bids: dict[float, float], asks: dict[float, float],
               *, gap: bool = False, no_data: bool = False) -> WallResult:
        def valid_book(book: dict[float, float]) -> bool:
            return (type(book) is _OwnedFloatBook or
                    (isinstance(book, dict) and bool(book) and
                     all(valid_number(p, positive=True) and valid_number(q, positive=True)
                         for p, q in book.items())))

        status: Status | None = None
        if gap:
            status = 'gap'
        elif no_data:
            status = 'no_data'
        elif (not valid_number(timestamp_ms) or not valid_book(bids) or not valid_book(asks)
              or max(bids) >= min(asks)
              or (self._timestamp is not None and timestamp_ms <= self._timestamp)):
            status = 'invalid'
        if status:
            self.reset()
            return WallResult(status)

        status = 'seed' if self._timestamp is None else 'ready'
        current: dict[tuple[Side, float], RawWall] = {}
        for side, book in (('bid', bids), ('ask', asks)):
            quantities = list(book.values())
            average = statistics.mean(quantities)
            deviation = statistics.stdev(quantities) if len(quantities) > 1 else 0.0
            threshold = max(WALL_THRESHOLD_ABS, average + WALL_THRESHOLD_SIGMA * deviation)
            for price in sorted(book, reverse=side == 'bid'):
                qty = book[price]
                if qty < threshold:
                    continue
                key = (side, price)
                old = self._walls.get(key)
                removed_at = self._recent.pop(key, None)
                first = (old.first_seen_ms if old else
                         removed_at if removed_at is not None and
                         timestamp_ms - removed_at < WALL_REAPPEAR_WINDOW * 1000 else timestamp_ms)
                current[key] = RawWall(side, price, qty, first, timestamp_ms,
                                       max(old.peak_qty, qty) if old else qty)

        removed = []
        for key, wall in self._walls.items():
            if key not in current:
                event = RemovedWall(wall, timestamp_ms)
                removed.append(event)
                self._history.append(event)
                self._recent.pop(key, None)
                self._recent[key] = timestamp_ms
        cutoff = timestamp_ms - WALL_REAPPEAR_WINDOW * 1000
        while self._recent and (next(iter(self._recent.values())) <= cutoff or
                                len(self._recent) > self._max_history):
            self._recent.popitem(last=False)
        self._walls, self._timestamp = current, timestamp_ms
        return WallResult(status, tuple(current.values()), tuple(removed))
