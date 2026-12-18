"""Exact-price L2 change inference driven by exchange timestamps."""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from numbers import Real

from backend.indicators.depth.book_tracker import BookChange


def valid_number(value, *, positive=False):
    return (isinstance(value, Real) and not isinstance(value, bool)
            and math.isfinite(value) and (value > 0 if positive else value >= 0))


class _OwnedFloatBook(dict):
    """Private handoff from raw arrays: fresh, nonempty, never mutated after validation."""

    @classmethod
    def from_arrays(cls, prices, quantities):
        # Only optimize built-ins; the caller uses its existing validator for other Reals.
        if type(prices) not in (list, tuple) or type(quantities) not in (list, tuple):
            return None
        if not prices or len(prices) != len(quantities):
            raise ValueError('invalid book arrays')
        book = cls()
        for price, quantity in zip(prices, quantities):
            if type(price) is not float or type(quantity) is not float:
                return None
            if not (0 < price < math.inf and 0 < quantity < math.inf):
                raise ValueError('invalid book level')
            book[price] = quantity
        if len(book) != len(prices):
            raise ValueError('invalid book level')
        return book


def _changed_prices(old: dict, new: dict) -> list[float]:
    old_qty = old.get
    changed = [price for price, qty in new.items() if old_qty(price) != qty]
    # Equal-sized books can still have removals if a new level took their place.
    if len(old) > len(new) or any(price not in old for price in changed):
        changed.extend(price for price in old if price not in new)
    changed.sort()
    return changed


def classify_change(before: float, after: float, trade_volume: float) -> str | None:
    """Clasifica un delta con la misma regla para emisión y validación."""
    delta = after - before
    if abs(delta) < 0.0001:
        return None
    if before == 0:
        return 'NEW_LEVEL'
    if delta > 0:
        return 'STACKING'
    if trade_volume >= abs(delta) * 0.8:
        return 'EXECUTION'
    return 'REMOVED_LEVEL' if after == 0 else 'PULLING'


@dataclass(frozen=True)
class SnapshotResult:
    """Status is ready, seed, gap, no_data, invalid, or overflow."""
    status: str
    timestamp_ms: int | float | None
    changes: tuple[BookChange, ...] = ()


class RawBookTracker:
    def __init__(self, trade_window_ms: int = 1000, max_trades: int = 10000):
        if (not isinstance(trade_window_ms, int) or isinstance(trade_window_ms, bool)
                or not isinstance(max_trades, int) or isinstance(max_trades, bool)
                or trade_window_ms <= 0 or max_trades <= 0):
            raise ValueError('trade bounds must be positive integers')
        self.trade_window_ms = trade_window_ms
        self._max_trades = max_trades
        self._trades = deque()
        self.reset()

    def reset(self) -> None:
        self._book = None
        self._timestamp = None
        self._overflow = False
        self._trades.clear()

    def add_trade(self, timestamp_ms: int, price: float, quantity: float, aggressor: str) -> None:
        if (not valid_number(timestamp_ms) or not valid_number(price, positive=True)
                or not valid_number(quantity, positive=True) or aggressor not in ('buy', 'sell')):
            raise ValueError('invalid trade')
        if self._book is None or self._overflow or timestamp_ms <= self._timestamp:
            return
        if len(self._trades) >= self._max_trades:
            self._trades.clear()
            self._overflow = True
            return
        self._trades.append((timestamp_ms, price, quantity, aggressor))

    def process_snapshot(self, timestamp_ms: int, bids: dict, asks: dict,
                         gap: bool = False, no_data: bool = False) -> SnapshotResult:
        def valid_book(book):
            return (type(book) is _OwnedFloatBook
                    or (isinstance(book, dict) and bool(book)
                        and all(valid_number(p, positive=True) and valid_number(q, positive=True)
                                for p, q in book.items())))

        status = None
        if self._overflow:
            status = 'overflow'
        elif gap:
            status = 'gap'
        elif no_data:
            status = 'no_data'
        elif (not valid_number(timestamp_ms) or not valid_book(bids) or not valid_book(asks)
              or max(bids) >= min(asks)
              or (self._timestamp is not None and timestamp_ms <= self._timestamp)):
            status = 'invalid'
        if status:
            self.reset()
            return SnapshotResult(status, timestamp_ms if valid_number(timestamp_ms) else None)

        current = tuple(book if type(book) is _OwnedFloatBook else dict(book)
                        for book in (bids, asks))
        if self._book is None:
            self._book, self._timestamp = current, timestamp_ms
            self._trades.clear()
            return SnapshotResult('seed', timestamp_ms)

        volumes = {}
        future = []
        for ts, price, quantity, aggressor in self._trades:
            if ts > timestamp_ms:
                future.append((ts, price, quantity, aggressor))
            elif ts > self._timestamp and ts >= timestamp_ms - self.trade_window_ms:
                key = ('bid' if aggressor == 'sell' else 'ask', price)
                volumes[key] = volumes.get(key, 0.0) + quantity
        self._trades.clear()
        self._trades.extend(future)
        changes = []
        for side, old, new in zip(('bid', 'ask'), self._book, current):
            # Keep the original ordering and numeric behavior for general dict callers.
            prices = (_changed_prices(old, new) if type(old) is type(new) is _OwnedFloatBook
                      else sorted(old.keys() | new.keys()))
            for price in prices:
                before, after = old.get(price, 0.0), new.get(price, 0.0)
                delta = after - before
                volume = volumes.get((side, price), 0.0)
                kind = classify_change(before, after, volume)
                if kind is None:
                    continue
                changes.append(BookChange(price, side, before, after, delta, kind, volume, timestamp_ms))
        self._book, self._timestamp = current, timestamp_ms
        return SnapshotResult('ready', timestamp_ms, tuple(changes))
