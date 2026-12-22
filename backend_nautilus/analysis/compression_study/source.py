"""Local read-only kline adapter for the compression study.

Normal valid-schema files reuse Setup Lab's `_price_rows`. Files whose optional
`taker_buy_volume` column has an unsupported Arrow type keep their observed
price bars and mark all aggressor data unknown; required price/schema errors
remain hard errors.
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pyarrow import types as arrow_types

from backend_nautilus.analysis.setup_lab.source import (
    MINUTES, MINUTE_MS, MarketDay, OHLCV, _price_rows, start_ms,
)

BASE_COLUMNS = ('open_time', *OHLCV, 'close_time', 'quote_volume')
REQUIRED_INTEGER_COLUMNS = ('open_time', 'close_time')
REQUIRED_NUMERIC_COLUMNS = (*OHLCV, 'quote_volume')
TAKER_COLUMN = 'taker_buy_volume'


def _inspect_schema(path: Path) -> bool:
    """Validate required schema and return whether optional taker is numeric."""
    try:
        with pq.ParquetFile(path) as reader:
            schema = reader.schema_arrow
    except pa.ArrowException as exc:
        raise ValueError(f'{path}: invalid klines Parquet file: {exc}') from exc
    names = set(schema.names)
    missing = [name for name in BASE_COLUMNS if name not in names]
    if missing:
        raise ValueError(f'{path}: expected klines columns {", ".join(BASE_COLUMNS)}; '
                         f'missing {", ".join(missing)}')
    for name in REQUIRED_INTEGER_COLUMNS:
        if not arrow_types.is_integer(schema.field(name).type):
            raise ValueError(f'{path}: expected integer klines column {name}')
    for name in REQUIRED_NUMERIC_COLUMNS:
        kind = schema.field(name).type
        if not (arrow_types.is_integer(kind) or arrow_types.is_floating(kind)):
            raise ValueError(f'{path}: expected numeric klines column {name}')
    if TAKER_COLUMN not in names:
        return True  # absent optional column: shared reader leaves it unknown
    kind = schema.field(TAKER_COLUMN).type
    return bool(arrow_types.is_integer(kind) or arrow_types.is_floating(kind))


def _base_price_rows(path: Path, day: date) -> np.ndarray:
    """Read required OHLCV slots only; unsupported optional flow stays NaN."""
    start = start_ms(day)
    result = np.full((MINUTES, 7), np.nan)
    with pq.ParquetFile(path) as reader:
        table = reader.read(columns=list(BASE_COLUMNS), use_threads=False)
    delta = table['open_time'].to_numpy() - start
    slots = delta // MINUTE_MS
    present = (np.isfinite(delta) & (delta % MINUTE_MS == 0) &
               (slots >= 0) & (slots < MINUTES))
    positions = slots[present].astype(int)
    duplicates = np.bincount(positions, minlength=MINUTES)[positions] > 1
    values = np.column_stack([table[name].to_numpy() for name in BASE_COLUMNS[1:]])[present]
    o, h, l, c, volume, close_time, quote_volume = values.T
    valid = ((l > 0) & (l <= np.minimum(o, c)) & (h >= np.maximum(o, c)) &
             (volume >= 0) & (quote_volume >= 0) &
             (close_time == start + (positions + 1) * MINUTE_MS - 1))
    use = ~duplicates & np.all(np.isfinite(values), axis=1) & valid
    result[positions[use], :6] = values[use][:, [0, 1, 2, 3, 4, 6]]
    return result


def _read_price_rows(path: Path, day: date) -> np.ndarray:
    result = np.full((MINUTES, 7), np.nan)
    if not path.is_file():
        return result
    taker_supported = _inspect_schema(path)
    if taker_supported:
        return _price_rows(path, day)
    return _base_price_rows(path, day)


class CompressionMarketSource:
    """Bounded read-only daily 1m kline source with local schema handling."""

    def __init__(self, data_dir: Path, extra_klines_dir: Path | None = None):
        self.root = Path(data_dir) / 'btcusdt'
        self.extra = Path(extra_klines_dir) if extra_klines_dir is not None else None
        self.day = lru_cache(maxsize=4)(self._load_day)

    def _load_day(self, day: date) -> MarketDay:
        filename = f'{day}.parquet'
        rows = _read_price_rows(self.root / 'klines_1m' / filename, day)
        bars = rows[:, :5].copy()
        quote_volume = rows[:, 5].copy()
        taker_buy = rows[:, 6].copy()
        filled = 0
        if self.extra is not None and not np.isfinite(bars[:, 0]).all():
            extra = _read_price_rows(self.extra / filename, day)
            use = ~np.isfinite(bars[:, 0]) & np.isfinite(extra[:, 0])
            bars[use] = extra[use, :5]
            quote_volume[use] = extra[use, 5]
            taker_buy[use] = extra[use, 6]
            filled = int(use.sum())
        unknown_five_minute = np.full(MINUTES // 5, np.nan)
        return MarketDay(bars, quote_volume, unknown_five_minute,
                         unknown_five_minute, filled, taker_buy)
