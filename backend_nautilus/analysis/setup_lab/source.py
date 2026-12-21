"""Read-only, bounded daily inputs; missing minute slots are never filled forward."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
import json
import math
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pyarrow import types as arrow_types

MINUTES = 1440
MINUTE_MS = 60_000
# forceOrder order side: SELL closes a long, BUY closes a short.
LIQUIDATION_SIDES = ('SELL', 'BUY')
EPOCH = date(1970, 1, 1)
OHLCV = ('open', 'high', 'low', 'close', 'volume')
FOOTPRINT_TFS = (5, 15, 60)
FOOTPRINT_BUCKET_WIDTH = 10.0
FOOTPRINT_BUCKET_STRIDE = 1_000_000  # bucket index < 1e6 for price < $10M
FOOTPRINT_BATCH_SIZE = 262_144
AGG_COLUMNS = ('price', 'quantity', 'timestamp', 'is_buyer_maker')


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
    """Read OHLCV, quote volume and optional taker buy volume into minute slots."""
    start = start_ms(day)
    result = np.full((MINUTES, 7), np.nan)
    if not path.is_file():
        return result
    base_columns = ('open_time', *OHLCV, 'close_time', 'quote_volume')
    with pq.ParquetFile(path) as reader:
        names = set(reader.schema_arrow.names)
        has_taker = 'taker_buy_volume' in names
        columns = list(base_columns) + (['taker_buy_volume'] if has_taker else [])
        table = reader.read(columns=columns, use_threads=False)
    delta = table['open_time'].to_numpy() - start
    slots = delta // MINUTE_MS
    present = np.isfinite(delta) & (delta % MINUTE_MS == 0) & (slots >= 0) & (slots < MINUTES)
    positions = slots[present].astype(int)
    duplicates = np.bincount(positions, minlength=MINUTES)[positions] > 1
    values = np.column_stack([table[c].to_numpy() for c in base_columns[1:]])[present]
    o, h, l, c, volume, close_time, quote_volume = values.T
    valid = ((l > 0) & (l <= np.minimum(o, c)) & (h >= np.maximum(o, c)) &
             (volume >= 0) & (quote_volume >= 0) &
             (close_time == start + (positions + 1) * MINUTE_MS - 1))
    use = ~duplicates & np.all(np.isfinite(values), axis=1) & valid
    result[positions[use], :6] = values[use][:, [0, 1, 2, 3, 4, 6]]
    if has_taker:
        taker_values = table['taker_buy_volume'].to_numpy()[present]
        valid_taker = (np.isfinite(taker_values) & (taker_values >= 0) &
                       (taker_values <= values[:, 4]))
        taker_use = use & valid_taker
        result[positions[taker_use], 6] = taker_values[taker_use]
    return result


@dataclass(frozen=True, slots=True)
class MarketDay:
    bars: np.ndarray
    quote_volume: np.ndarray
    oi: np.ndarray
    ratio: np.ndarray
    extra_minutes: int
    taker_buy: np.ndarray | None = None


@dataclass(frozen=True, slots=True)
class FootprintDay:
    counts: dict[int, np.ndarray]
    max_notional: dict[int, np.ndarray]
    large_buy_count: dict[int, np.ndarray]
    large_sell_count: dict[int, np.ndarray]
    large_buy_notional: dict[int, np.ndarray]
    large_sell_notional: dict[int, np.ndarray]
    buckets: dict[int, list[dict[int, tuple[float, float]]]]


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
        self.liquidations = lru_cache(maxsize=2)(self._load_liquidations)
        self._footprint_status: dict[date, str] = {}
        self.footprint = lru_cache(maxsize=2)(self._load_footprint)

    def footprint_path(self, day: date) -> Path:
        return self.root / 'aggTrades' / f'{day}.parquet'

    def footprint_status(self, day: date) -> str | None:
        return self._footprint_status.get(day)

    def record_footprint_status(self, day: date, status: str) -> None:
        self._footprint_status[day] = status

    def iter_agg_trade_batches(self, day: date, batch_size: int = FOOTPRINT_BATCH_SIZE):
        """Stream one UTC day of aggTrades in bounded row-group batches."""
        path = self.footprint_path(day)
        if not path.is_file():
            raise FileNotFoundError(path)
        start = start_ms(day)
        with pq.ParquetFile(path) as reader:
            schema = reader.schema_arrow
            if not set(AGG_COLUMNS).issubset(schema.names):
                raise ValueError(f'{path}: expected aggTrades columns {", ".join(AGG_COLUMNS)}')
            for name in ('price', 'quantity'):
                kind = schema.field(name).type
                if not (arrow_types.is_integer(kind) or arrow_types.is_floating(kind)):
                    raise ValueError(f'{path}: expected numeric aggTrades {name}')
            if not arrow_types.is_integer(schema.field('timestamp').type):
                raise ValueError(f'{path}: expected integer millisecond aggTrades timestamp')
            if not arrow_types.is_boolean(schema.field('is_buyer_maker').type):
                raise ValueError(f'{path}: expected boolean is_buyer_maker')
            for batch in reader.iter_batches(batch_size=batch_size,
                                             columns=list(AGG_COLUMNS), use_threads=False):
                if batch.num_rows == 0:
                    continue
                arrays = []
                for name in AGG_COLUMNS:
                    column = batch.column(batch.schema.get_field_index(name))
                    if column.null_count:
                        raise ValueError(f'{path}: null aggTrades {name}')
                    arrays.append(column.to_numpy(zero_copy_only=False))
                price = np.asarray(arrays[0], dtype=np.float64)
                quantity = np.asarray(arrays[1], dtype=np.float64)
                timestamp = np.asarray(arrays[2], dtype=np.int64)
                buyer_maker = np.asarray(arrays[3], dtype=bool)
                valid = (np.isfinite(price) & (price > 0) & (price < 10_000_000) &
                         np.isfinite(quantity) & (quantity > 0) &
                         (timestamp >= start) & (timestamp < start + MINUTES * MINUTE_MS))
                if not bool(valid.all()):
                    raise ValueError(f'{path}: invalid aggTrades row '
                                     '(positive finite price/quantity, UTC millisecond timestamp)')
                yield price, quantity, timestamp, buyer_maker

    def _load_footprint(self, day: date, large_threshold: float | None) -> FootprintDay | None:
        """Aggregate one day of aggTrades per minute into TF bars; never all days."""
        path = self.footprint_path(day)
        if not path.is_file():
            self._footprint_status[day] = 'missing'
            return None
        try:
            batches = list(self.iter_agg_trade_batches(day))
        except (OSError, ValueError, pa.ArrowException):
            self._footprint_status[day] = 'invalid'
            return None
        if batches:
            price = np.concatenate([item[0] for item in batches])
            quantity = np.concatenate([item[1] for item in batches])
            timestamp = np.concatenate([item[2] for item in batches])
            buyer_maker = np.concatenate([item[3] for item in batches])
        else:
            price = quantity = np.empty(0, dtype=np.float64)
            timestamp = np.empty(0, dtype=np.int64)
            buyer_maker = np.empty(0, dtype=bool)
        start = start_ms(day)
        notional = price * quantity
        minute = ((timestamp - start) // MINUTE_MS).astype(np.int64)
        use_large = (large_threshold is not None and math.isfinite(large_threshold))
        is_buy = ~buyer_maker
        bucket = np.floor(price / FOOTPRINT_BUCKET_WIDTH).astype(np.int64)
        counts_out: dict[int, np.ndarray] = {}
        max_out: dict[int, np.ndarray] = {}
        lb_count: dict[int, np.ndarray] = {}
        ls_count: dict[int, np.ndarray] = {}
        lb_notional: dict[int, np.ndarray] = {}
        ls_notional: dict[int, np.ndarray] = {}
        buckets_out: dict[int, list[dict[int, tuple[float, float]]]] = {}
        for tf in FOOTPRINT_TFS:
            nbars = MINUTES // tf
            bar = minute // tf if len(minute) else np.empty(0, dtype=np.int64)
            counts_out[tf] = np.bincount(bar, minlength=nbars).astype(np.int64)
            maxima = np.zeros(nbars, dtype=np.float64)
            if len(notional):
                np.maximum.at(maxima, bar, notional)
            max_out[tf] = maxima
            if use_large and len(notional):
                large = notional >= float(large_threshold)
                buy_large = large & is_buy
                sell_large = large & buyer_maker
                lb_count[tf] = np.bincount(bar[buy_large], minlength=nbars).astype(np.int64)
                ls_count[tf] = np.bincount(bar[sell_large], minlength=nbars).astype(np.int64)
                lb_notional[tf] = np.bincount(bar[buy_large], weights=notional[buy_large],
                                              minlength=nbars)
                ls_notional[tf] = np.bincount(bar[sell_large], weights=notional[sell_large],
                                              minlength=nbars)
            else:
                lb_count[tf] = np.zeros(nbars, dtype=np.int64)
                ls_count[tf] = np.zeros(nbars, dtype=np.int64)
                lb_notional[tf] = np.zeros(nbars, dtype=np.float64)
                ls_notional[tf] = np.zeros(nbars, dtype=np.float64)
            bar_buckets: list[dict[int, tuple[float, float]]] = [{} for _ in range(nbars)]
            if len(price):
                keys = bar * FOOTPRINT_BUCKET_STRIDE + bucket
                unique, inverse = np.unique(keys, return_inverse=True)
                buy_vol = np.bincount(inverse, weights=np.where(is_buy, quantity, 0.),
                                      minlength=len(unique))
                sell_vol = np.bincount(inverse, weights=np.where(buyer_maker, quantity, 0.),
                                       minlength=len(unique))
                for key, buy_value, sell_value in zip(unique.tolist(), buy_vol.tolist(),
                                                      sell_vol.tolist()):
                    bar_idx, bucket_idx = divmod(int(key), FOOTPRINT_BUCKET_STRIDE)
                    bar_buckets[bar_idx][bucket_idx] = (buy_value, sell_value)
            buckets_out[tf] = bar_buckets
        self._footprint_status[day] = 'ok'
        return FootprintDay(counts_out, max_out, lb_count, ls_count,
                            lb_notional, ls_notional, buckets_out)

    def _load_liquidations(self, day: date) -> np.ndarray | None:
        """Return minute notional by forceOrder side; no file means unknown."""
        path = self.root / 'liquidations' / f'{day}.parquet'
        if not path.is_file():
            return None
        columns = ('timestamp', 'price', 'quantity', 'side')
        with pq.ParquetFile(path) as reader:
            schema = reader.schema_arrow
            if not set(columns).issubset(schema.names):
                raise ValueError(f'{path}: expected liquidation columns {", ".join(columns)}')
            if not all(arrow_types.is_integer(schema.field(c).type) or
                       arrow_types.is_floating(schema.field(c).type) for c in columns[:3]):
                raise ValueError(f'{path}: expected numeric liquidation timestamp, price and quantity')
            table = reader.read(columns=list(columns), use_threads=False)
        delta = table['timestamp'].to_numpy().astype(float) - start_ms(day)
        price = table['price'].to_numpy().astype(float)
        quantity = table['quantity'].to_numpy().astype(float)
        sides = table['side'].to_numpy()
        with np.errstate(over='ignore', invalid='ignore'):
            notional = price * quantity
        if not (np.all((delta >= 0) & (delta < MINUTES * MINUTE_MS) & (delta % 1 == 0))
                and np.all((price > 0) & (quantity > 0) & (notional > 0) & np.isfinite(notional))
                and np.isin(sides, LIQUIDATION_SIDES).all()):
            raise ValueError(f'{path}: invalid liquidation row (UTC millisecond, positive notional, SELL/BUY)')
        slots = (delta // MINUTE_MS).astype(int)
        result = np.column_stack([np.bincount(slots[sides == side], weights=notional[sides == side],
                                              minlength=MINUTES) for side in LIQUIDATION_SIDES])
        if not np.isfinite(result).all():
            raise ValueError(f'{path}: liquidation minute notional overflow')
        return result

    def _load_day(self, day: date) -> MarketDay:
        filename = f'{day}.parquet'
        start = start_ms(day)
        rows = _price_rows(self.root / 'klines_1m' / filename, day)
        bars = rows[:, :5].copy()
        quote_volume = rows[:, 5].copy()
        taker_buy = rows[:, 6].copy()
        filled = 0
        if self.extra is not None and not np.isfinite(bars[:, 0]).all():
            extra = _price_rows(self.extra / filename, day)
            use = ~np.isfinite(bars[:, 0]) & np.isfinite(extra[:, 0])
            bars[use] = extra[use, :5]
            quote_volume[use] = extra[use, 5]
            taker_buy[use] = extra[use, 6]
            filled = int(use.sum())
        oi = _slots(self.root/'oi_history'/filename,
                    ('timestamp','sum_open_interest','sum_open_interest_value'),
                    start, 5*MINUTE_MS, MINUTES//5, lambda a, _: (a > 0).all(axis=1))[:, 0]
        ratio = _slots(self.root/'net_positions'/filename,
                       ('timestamp','longAccount','shortAccount','longShortRatio'),
                       start, 5*MINUTE_MS, MINUTES//5,
                       lambda a, _: ((a[:, :2] >= 0) & (a[:, :2] <= 1)).all(axis=1) & (a[:, 2] > 0))[:, 2]
        return MarketDay(bars, quote_volume, oi, ratio, filled, taker_buy)