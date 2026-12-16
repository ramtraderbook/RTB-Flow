"""Read-only, bounded daily inputs; missing minute slots are never filled forward."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

MINUTES = 1440
MINUTE_MS = 60_000
EPOCH = date(1970, 1, 1)
OHLCV = ('open', 'high', 'low', 'close', 'volume')


def start_ms(day: date) -> int:
    return (day - EPOCH).days * MINUTES * MINUTE_MS


def _slots(path: Path, columns: tuple[str, ...], start: int, step: int, n: int, valid) -> np.ndarray:
    result = np.full((n, len(columns)-1), np.nan)
    if not path.is_file():
        return result
    # ParquetFile avoids dataset discovery or inferred hive paths.
    with pq.ParquetFile(path) as reader:
        table = reader.read(columns=list(columns), use_threads=False)
    delta = table[columns[0]].to_numpy() - start
    slots = (delta // step)
    present = np.isfinite(delta) & (delta % step == 0) & (slots >= 0) & (slots < n)
    positions = slots[present].astype(int)
    duplicates = np.bincount(positions, minlength=n)[positions] > 1
    values = np.column_stack([table[c].to_numpy() for c in columns[1:]])[present]
    use = ~duplicates & np.all(np.isfinite(values), axis=1) & valid(values, positions)
    result[positions[use]] = values[use]
    return result


def _price_rows(path: Path, day: date) -> np.ndarray:
    start = start_ms(day)

    def valid(rows, slots):
        o, h, l, c, volume, close_time, quote_volume = rows.T
        return ((l > 0) & (l <= np.minimum(o, c)) & (h >= np.maximum(o, c)) &
                (volume >= 0) & (quote_volume >= 0) & (close_time == start+(slots+1)*MINUTE_MS-1))

    return _slots(path, ('open_time', *OHLCV, 'close_time', 'quote_volume'), start, MINUTE_MS,
                  MINUTES, valid)[:, :5].copy()


@dataclass(frozen=True, slots=True)
class MarketDay:
    bars: np.ndarray
    oi: np.ndarray
    ratio: np.ndarray
    extra_minutes: int


class MarketSource:
    """The primary root contains btcusdt/; the optional root is a kline directory."""
    def __init__(self, data_dir: Path, extra_klines_dir: Path | None = None):
        self.root = data_dir / 'btcusdt'
        self.extra = extra_klines_dir
        self.funding_schema = 'missing file'
        self.funding: dict[int, float] = {}
        funding_file = self.root / 'funding_rate' / 'funding_rates.json'
        if funding_file.is_file():
            record = json.loads(funding_file.read_text(encoding='utf-8'))
            if not isinstance(record, dict) or not isinstance(record.get('rows'), list):
                raise ValueError(f'{funding_file}: expected funding object with a rows array')
            self.funding_schema = f"{record.get('schema_version', 'unknown')}; rows=[timestamp_ms, rate]"
            for row in record['rows']:
                if (not isinstance(row, list) or len(row) != 2 or type(row[0]) is not int or
                        type(row[1]) not in (int, float) or not np.isfinite(row[1])):
                    raise ValueError(f'{funding_file}: invalid funding row (expected timestamp_ms, rate)')
                t, rate = row
                if t in self.funding:
                    raise ValueError(f'{funding_file}: duplicate funding timestamp {t}')
                self.funding[t] = float(rate)
        self.day = lru_cache(maxsize=4)(self._load_day)

    def _load_day(self, day: date) -> MarketDay:
        filename = f'{day}.parquet'
        start = start_ms(day)
        bars = _price_rows(self.root / 'klines_1m' / filename, day)
        filled = 0
        if self.extra is not None and not np.isfinite(bars[:, 0]).all():
            extra = _price_rows(self.extra / filename, day)
            use = ~np.isfinite(bars[:, 0]) & np.isfinite(extra[:, 0])
            bars[use] = extra[use]
            filled = int(use.sum())
        oi = _slots(self.root/'oi_history'/filename,
                    ('timestamp','sum_open_interest','sum_open_interest_value'),
                    start, 5*MINUTE_MS, MINUTES//5, lambda a, _: (a > 0).all(axis=1))[:, 0]
        ratio = _slots(self.root/'net_positions'/filename,
                       ('timestamp','longAccount','shortAccount','longShortRatio'),
                       start, 5*MINUTE_MS, MINUTES//5,
                       lambda a, _: ((a[:, :2] >= 0) & (a[:, :2] <= 1)).all(axis=1) & (a[:, 2] > 0))[:, 2]
        return MarketDay(bars, oi, ratio, filled)