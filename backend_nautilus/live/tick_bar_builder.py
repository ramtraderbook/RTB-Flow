"""Exchange-time, tick-driven bars using the canonical backtest aggregator."""
from __future__ import annotations

from copy import deepcopy

import pandas as pd

from backend_nautilus.data.catalog_helpers import (
    BAR_SPECS, BarCarry, bar_types_for, bars_from_df, canonical_sort_bars,
)


class TickBarBuilder:
    """Close buckets only when a later exchange-time tick proves their closure."""

    def __init__(self, instrument, bar_types, carry=None):
        self._instrument = instrument
        allowed = set(bar_types_for(instrument))
        self._types = set(bar_types)
        if not self._types <= allowed:
            raise ValueError('unsupported external bar type')
        self._carry = deepcopy(carry) if carry is not None else BarCarry()
        self._rows = []
        self._last_ts = None
        self._duration = BAR_SPECS['5m'][0]
        if '5m' in self._carry.pending:
            self._bucket = self._carry.pending['5m'][0]
        elif '5m' in self._carry.last:
            self._bucket = self._carry.last['5m'][0] + self._duration
        else:
            self._bucket = None

    def _frame(self):
        return pd.DataFrame(self._rows, columns=['timestamp', 'price', 'quantity']).astype(
            {'timestamp': 'int64', 'price': 'float64', 'quantity': 'float64'})

    def on_tick(self, ts_ns, price, qty, is_buyer_maker):
        ts = int(ts_ns) // 1_000_000
        if self._last_ts is not None and ts < self._last_ts:
            raise ValueError('tick timestamps must not decrease')
        bucket = ts // self._duration * self._duration
        emitted = []
        if self._bucket is not None and bucket < self._bucket:
            raise ValueError('tick precedes carry')
        if self._bucket is not None and bucket > self._bucket:
            emitted = bars_from_df(self._frame(), self._instrument, carry=self._carry, window_end_ms=bucket)
            self._rows.clear()
        self._bucket = bucket
        self._rows.append((ts, float(price), float(qty)))
        self._last_ts = ts
        return [bar for bar in canonical_sort_bars(emitted) if bar.bar_type in self._types]

    def carry(self):
        result = deepcopy(self._carry)
        if self._rows:
            bars = bars_from_df(self._frame(), self._instrument, carry=result, window_end_ms=self._last_ts + 1)
            if bars:
                raise ValueError('unpublished bars while capturing carry')
        return result
