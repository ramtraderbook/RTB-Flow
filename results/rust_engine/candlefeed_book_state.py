"""Bounded, in-memory depth research kernel; not a full raw L2 book.

Only buckets wholly inside the anchor's side-specific support are returned.
Bids are descending, asks ascending, truncated to 20 without padding. Anchor
and buffered updates are invisible until a bridge and its causal availability.
Any invalid event poisons the instance; construct a new one to recover.
"""
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction


@dataclass(frozen=True)
class Snapshot:
    last_id: int
    available_ns: int
    bids: tuple
    asks: tuple


def _decimal(value, positive=False):
    if type(value) is not Decimal or not value.is_finite() or value < 0 or (positive and value == 0):
        raise ValueError('invalid decimal')
    return value


def _integer(value):
    if type(value) is not int or value < 0:
        raise ValueError('invalid integer')
    return value


def _exact_decimal(value):
    # Decimal inputs have finite base-10 expansions; avoid context rounding.
    den = value.denominator
    twos = fives = 0
    while den % 2 == 0:
        den //= 2; twos += 1
    while den % 5 == 0:
        den //= 5; fives += 1
    scale = max(twos, fives)
    n = value.numerator * 2 ** (scale - twos) * 5 ** (scale - fives)
    return Decimal((0, tuple(int(c) for c in str(n)), -scale))


class Book:
    def __init__(self, bids, asks, last_update_id, recv_ns):
        _integer(last_update_id); _integer(recv_ns)
        if type(bids) is not dict or type(asks) is not dict or not bids or not asks:
            raise ValueError('invalid anchor')
        self._book = {}
        for side, source in (('bid', bids), ('ask', asks)):
            self._book[side] = {_decimal(p, True): _decimal(q, True) for p, q in source.items()}
        self._lower = min(bids)
        self._upper = max(asks)
        self._check_book(self._book)
        self._anchor = self._last = last_update_id
        self._available = recv_ns
        self._clock = None
        self._bridged = False
        self._failed = False

    @staticmethod
    def _check_book(book):
        if not book['bid'] or not book['ask'] or max(book['bid']) >= min(book['ask']):
            raise ValueError('empty or crossed book')

    def apply(self, U, u, pu, avail_ns, levels):
        if self._failed:
            raise ValueError('book failed')
        try:
            for x in (U, u, pu, avail_ns): _integer(x)
            if U > u or type(levels) not in (list, tuple):
                raise ValueError('invalid event')
            parsed = {}
            for row in levels:
                if type(row) not in (list, tuple) or len(row) != 3:
                    raise ValueError('invalid level')
                side, p, q = row
                if type(side) is not str or side not in ('bid', 'ask'):
                    raise ValueError('invalid side')
                _decimal(p, True); _decimal(q)
                key = (side, p)
                if key in parsed and parsed[key] != q:
                    raise ValueError('conflicting level')
                parsed[key] = q
            if not self._bridged and u < self._anchor:
                return None
            if self._bridged:
                if avail_ns < self._clock or u <= self._last or pu != self._last:
                    raise ValueError('noncausal or discontinuous event')
            elif not (U <= self._anchor <= u or (pu == self._anchor and u > self._anchor)):
                raise ValueError('missing bridge')
            book = {s: dict(v) for s, v in self._book.items()}
            for (side, p), q in parsed.items():
                if (side == 'bid' and p < self._lower) or (side == 'ask' and p > self._upper):
                    continue
                if q: book[side][p] = q
                else: book[side].pop(p, None)
            self._check_book(book)
            self._book = book
            self._last = u
            self._available = max(self._available, avail_ns)
            self._clock = avail_ns
            self._bridged = True
        except (ValueError, TypeError):
            self._failed = True
            raise

    def sample(self, now_ns):
        if self._failed:
            raise ValueError('book failed')
        _integer(now_ns)
        if not self._bridged or now_ns < self._available:
            return None
        def project(side):
            sums = {}
            for p, q in self._book[side].items():
                bucket = (Fraction(p) // 100) * 100
                if side == 'bid' and bucket < self._lower:
                    continue
                if side == 'ask' and bucket + 100 > self._upper:
                    continue
                sums[bucket] = sums.get(bucket, Fraction()) + Fraction(q)
            return tuple((p, _exact_decimal(sums[p])) for p in sorted(sums, reverse=side == 'bid')[:20])
        bids, asks = project('bid'), project('ask')
        if not bids or not asks:
            self._failed = True
            raise ValueError('no complete bucket')
        return Snapshot(self._last, self._available, bids, asks)
