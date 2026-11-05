"""Sim-time adapter for the shared legacy pulling calculation."""
from __future__ import annotations

import math

from backend.indicators.depth.book_tracker import BookChange
from backend.indicators.depth.pulling import PullingDetector
from backend_nautilus.indicators.depth.raw_book_tracker import (
    SnapshotResult,
    classify_change,
    valid_number,
)


class RawPullingDetector:
    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self._detector = PullingDetector()
        self._last_timestamp = None

    def set_price(self, price: float) -> None:
        if not valid_number(price, positive=True):
            raise ValueError('invalid reference price')
        self._detector.set_price(price)

    def update(self, result: SnapshotResult, price: float | None = None) -> None:
        if not isinstance(result, SnapshotResult) or result.status not in (
                'ready', 'seed', 'gap', 'no_data', 'invalid', 'overflow'):
            raise ValueError('invalid snapshot result')
        if price is not None and not valid_number(price, positive=True):
            raise ValueError('invalid reference price')
        if result.status in ('ready', 'seed'):
            if (not valid_number(result.timestamp_ms)
                    or (self._last_timestamp is not None and result.timestamp_ms <= self._last_timestamp)):
                raise ValueError('invalid snapshot timestamp')
        elif result.timestamp_ms is not None and not valid_number(result.timestamp_ms):
            raise ValueError('invalid snapshot timestamp')
        if not isinstance(result.changes, tuple) or (result.status != 'ready' and result.changes):
            raise ValueError('invalid changes')
        for ch in result.changes:
            if (not isinstance(ch, BookChange) or ch.side not in ('bid', 'ask')
                    or ch.change_type not in ('PULLING', 'REMOVED_LEVEL', 'EXECUTION', 'NEW_LEVEL', 'STACKING')
                    or not valid_number(ch.price, positive=True)
                    or not valid_number(ch.qty_before) or not valid_number(ch.qty_after)
                    or not isinstance(ch.qty_delta, (int, float))
                    or isinstance(ch.qty_delta, bool)
                    or not valid_number(abs(ch.qty_delta))
                    or not valid_number(ch.trade_volume) or ch.timestamp != result.timestamp_ms):
                raise ValueError('invalid change')
            if (not math.isclose(ch.qty_delta, ch.qty_after - ch.qty_before,
                                 rel_tol=1e-9, abs_tol=1e-12)
                    or ch.change_type != classify_change(
                        ch.qty_before, ch.qty_after, ch.trade_volume)):
                raise ValueError('inconsistent change')
        if result.status != 'ready':
            self.reset()
            if result.status == 'seed':
                self._last_timestamp = result.timestamp_ms
            if price is not None:
                self.set_price(price)
            return
        if price is not None:
            self.set_price(price)
        self._last_timestamp = result.timestamp_ms
        self._detector.on_book_changes(list(result.changes), {}, {})
        if not result.changes:
            self._detector._last_event_ts_s = result.timestamp_ms / 1000.0
            self._detector._calculate_indicators(result.timestamp_ms / 1000.0)

    def get_indicators(self) -> dict:
        return self._detector.get_indicators()

    def get_recent_significant(self, window_seconds: float = 10.0) -> list:
        if not valid_number(window_seconds):
            raise ValueError('invalid window')
        return self._detector.get_recent_significant(window_seconds)
