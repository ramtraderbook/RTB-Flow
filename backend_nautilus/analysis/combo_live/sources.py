"""Read-only stored input adapters, public REST client and top-up parsers."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
import math
from pathlib import Path
import time
import urllib.parse
import urllib.request

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from backend_nautilus.analysis.compression_study.engine import _iter_tf_bars
from backend_nautilus.analysis.compression_study.source import (
    CompressionMarketSource,
)
from backend_nautilus.analysis.external_study.inputs import (
    COINBASE_FILE, HourlyCloseRows, load_coinbase_1h,
)
from backend_nautilus.analysis.positioning_study.inputs import (
    MetricSeries, _schema_types, load_funding_rates, load_hourly,
)

from .history import HistoryState
from .models import (
    FUNDING_GRID_MS, FUNDING_GRID_TOLERANCE_MS, FUNDING_RATE_CAP, MS_DAY,
    MS_HOUR, MS_MINUTE, METRIC_GRID_MS, FetchError, SchemaError,
    TransportError,
)
from .timeutil import (
    EPOCH_ORD, MINUTES, abs_minutes_to_ms, abs_to_date, abs_to_iso,
    ms_to_abs_minutes, ms_to_iso,
)

GENERIC_USER_AGENT = 'RTB-Flow-combo-live/1.0 (public-data research logger)'

FAPI_URL = 'https://fapi.binance.com'
TIME_URL = FAPI_URL + '/fapi/v1/time'
KLINES_URL = FAPI_URL + '/fapi/v1/klines'
FUNDING_URL = FAPI_URL + '/fapi/v1/fundingRate'
TOP_POSITION_URL = FAPI_URL + '/futures/data/topLongShortPositionRatio'
GLOBAL_ACCOUNT_URL = FAPI_URL + '/futures/data/globalLongShortAccountRatio'
SPOT_KLINES_URL = 'https://api.binance.com/api/v3/klines'
COINBASE_URL = 'https://api.exchange.coinbase.com/products/BTC-USD/candles'


class SystemClock:
    def now_ms(self) -> int:
        return int(time.time() * 1000)

    def sleep(self, seconds: float) -> None:
        time.sleep(float(seconds))


class UrllibTransport:
    def get_json(self, url: str, params: dict | None, timeout_s: float = 10.0):
        query = urllib.parse.urlencode(
            [(key, value) for key, value in (params or {}).items()
             if value is not None])
        full = url + ('?' + query if query else '')
        request = urllib.request.Request(
            full, headers={'User-Agent': GENERIC_USER_AGENT,
                           'Accept': 'application/json'})
        try:
            with urllib.request.urlopen(request,
                                        timeout=float(timeout_s)) as response:
                raw = response.read()
            return json.loads(raw.decode('utf-8'))
        except Exception as exc:
            raise TransportError(f'HTTP request failed for {url}: {exc}') \
                from None


class RetryingFetcher:
    """Bounded retries that finish before the supplied deadline."""

    def __init__(self, transport, clock, deadline_ms: int, *,
                 max_attempts: int = 3, backoff_s: float = 0.5,
                 request_timeout_s: float = 10.0):
        self.transport = transport
        self.clock = clock
        self.deadline_ms = int(deadline_ms)
        self.max_attempts = max(1, int(max_attempts))
        self.backoff_s = max(0.0, float(backoff_s))
        self.request_timeout_s = max(0.05, float(request_timeout_s))

    def get_json(self, url: str, params: dict | None = None):
        attempts = 0
        last_error: Exception | None = None
        while attempts < self.max_attempts:
            now = int(self.clock.now_ms())
            if now >= self.deadline_ms:
                break
            remaining_s = max(0.001, (self.deadline_ms - now) / 1000.0)
            timeout_s = min(self.request_timeout_s, remaining_s)
            attempts += 1
            try:
                return self.transport.get_json(url, params or {},
                                               timeout_s=timeout_s)
            except Exception as exc:
                last_error = exc
            if attempts >= self.max_attempts:
                break
            delay = self.backoff_s * attempts
            remaining_ms = self.deadline_ms - int(self.clock.now_ms())
            if remaining_ms <= 0:
                break
            delay = min(delay, max(0.0, remaining_ms / 1000.0))
            if delay <= 0:
                break
            self.clock.sleep(delay)
        raise FetchError(
            f'request failed for {url} after {attempts} attempt(s) before '
            f'deadline: {last_error}')


def _number(value, label: str) -> float:
    if isinstance(value, bool) or value is None:
        raise SchemaError(f'invalid numeric value for {label}')
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise SchemaError(f'invalid numeric value for {label}') from None
    if not math.isfinite(number):
        raise SchemaError(f'non-finite value for {label}')
    return number


def _integer(value, label: str) -> int:
    if isinstance(value, bool) or value is None:
        raise SchemaError(f'invalid integer value for {label}')
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value) or not float(value).is_integer():
            raise SchemaError(f'invalid integer value for {label}')
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            raise SchemaError(f'invalid integer value for {label}') from None
    raise SchemaError(f'invalid integer value for {label}')


# ------------------------------------------------------------------ stored inputs


def load_stored_metrics(path: Path, start_ms: int, cutoff_ms: int
                        ) -> dict[int, tuple[float | None, float | None]]:
    resolved = Path(path)
    if not resolved.is_file():
        raise ValueError(f'--metrics-file must be an existing file: {resolved}')
    required = {
        'ts': 'int',
        'sum_toptrader_long_short_ratio': 'float',
        'count_long_short_ratio': 'float',
    }
    _schema_types(resolved, required)
    columns = ['ts', 'sum_toptrader_long_short_ratio',
               'count_long_short_ratio']
    try:
        table = pq.read_table(
            resolved, columns=columns,
            filters=[('ts', '>=', int(start_ms)),
                     ('ts', '<', int(cutoff_ms))],
            use_threads=False)
    except (OSError, pa.ArrowException) as exc:
        raise ValueError(f'{resolved}: failed to read metrics: {exc}') \
            from None
    ts = np.asarray(table['ts'].to_numpy(zero_copy_only=False),
                    dtype=np.int64)
    if ts.size:
        order = np.argsort(ts, kind='stable')
        ts = ts[order]
        if np.any(ts[1:] == ts[:-1]):
            raise ValueError(f'{resolved}: duplicate ts rows in metrics window')
    else:
        order = np.array([], dtype=np.int64)
    a = np.asarray(table['sum_toptrader_long_short_ratio']
                   .to_numpy(zero_copy_only=False), dtype=np.float64)[order]
    b = np.asarray(table['count_long_short_ratio']
                   .to_numpy(zero_copy_only=False), dtype=np.float64)[order]
    out: dict[int, tuple[float | None, float | None]] = {}
    for index in range(ts.size):
        va = a[index]
        vb = b[index]
        out[int(ts[index])] = (
            float(va) if math.isfinite(va) else None,
            float(vb) if math.isfinite(vb) else None,
        )
    return out


def load_stored_funding(path: Path, cutoff_ms: int) -> dict[int, float]:
    try:
        return load_funding_rates(Path(path), int(cutoff_ms))
    except ValueError:
        raise


def load_stored_spot(path: Path, cutoff_ms: int
                     ) -> dict[int, float | None]:
    series = load_hourly(Path(path), '--spot-1h-file', int(cutoff_ms))
    out: dict[int, float | None] = {}
    for i in range(series.open_time_ms.size):
        stamp = int(series.open_time_ms[i])
        close = float(series.close[i])
        if bool(series.valid[i]) and math.isfinite(close) and close > 0.0:
            out[stamp] = close
        else:
            out[stamp] = None
    return out


def load_stored_coinbase(path: Path, cutoff_ms: int
                         ) -> dict[int, float | None]:
    rows = load_coinbase_1h(Path(path), int(cutoff_ms))
    return {int(key): (None if value is None else float(value))
            for key, value in rows.rows.items()}


def load_stored_daily(
        paths, first_day: date, last_day: date, *, now_ms: int | None = None,
        recent_opens_from_day: date | None = None
) -> tuple[dict[int, tuple[float, float, float, float]],
           dict[int, float], dict[int, float]]:
    """Read daily bars/marks from stored 1m klines and optional recent opens."""
    source = CompressionMarketSource(Path(paths.data_dir),
                                     Path(paths.extra_klines_dir))
    daily_bars: dict[int, tuple[float, float, float, float]] = {}
    daily_marks: dict[int, float] = {}
    recent_opens: dict[int, float] = {}
    day = first_day
    while day <= last_day:
        market = source.day(day)
        day_ord = day.toordinal()
        bars = market.bars
        # Complete UTC day bars use the same _iter_tf_bars completeness test.
        for _start, complete, high, low, close, _vol, _taker in _iter_tf_bars(
                market, day_ord, 1440, with_flow=False):
            if not complete:
                break
            open_ = (float(bars[0, 0]) if bars.shape[0] > 0 else math.nan)
            if math.isfinite(open_) and open_ > 0.0:
                daily_marks[day_ord] = open_
                daily_bars[day_ord] = (open_, float(high), float(low),
                                       float(close))
            break
        if (recent_opens_from_day is not None
                and day >= recent_opens_from_day):
            day_start_ms = (day - date(1970, 1, 1)).days * MS_DAY
            for minute in range(MINUTES):
                if bars.shape[0] > minute:
                    raw = float(bars[minute, 0])
                    if math.isfinite(raw) and raw > 0.0:
                        stamp = day_start_ms + minute * MS_MINUTE
                        if now_ms is None or stamp + MS_MINUTE <= now_ms:
                            recent_opens[stamp] = raw
        day += __import__('datetime').timedelta(days=1)
    return daily_bars, daily_marks, recent_opens


def load_stored_init_raw(paths, history_start_day: date, now_ms: int,
                         config) -> HistoryState:
    """Build a compact HistoryState raw layer from existing research files."""
    state = HistoryState(config)
    cutoff_ms = int(now_ms) + 1
    # Funding from the stored JSON table.
    state.funding_rates = load_stored_funding(paths.funding_file, cutoff_ms)
    state.funding_through_ms = max(state.funding_rates) \
        if state.funding_rates else None
    # Ratio metrics 5m over the warm window plus enough leading context.
    start_ms = abs_minutes_to_ms(
        (history_start_day - __import__('datetime').timedelta(days=1))
        .toordinal() * MINUTES)
    state.metrics_raw = load_stored_metrics(
        paths.metrics_file, start_ms, cutoff_ms)
    state.metrics_through_ms = max(state.metrics_raw) \
        if state.metrics_raw else None
    # Hourly spot and Coinbase closes, only completed at/ before now.
    spot = load_stored_spot(paths.spot_1h_file, cutoff_ms)
    state.spot_rows = {
        ts: value for ts, value in spot.items()
        if ts + MS_HOUR <= int(now_ms)
        and ts >= abs_minutes_to_ms(
            (history_start_day - __import__('datetime').timedelta(days=8))
            .toordinal() * MINUTES)
    }
    state.spot_through_ms = max(state.spot_rows) if state.spot_rows else None
    coinbase_path = Path(paths.external_dir) / COINBASE_FILE
    coin = load_stored_coinbase(coinbase_path, cutoff_ms)
    state.coinbase_rows = {
        ts: value for ts, value in coin.items()
        if ts + MS_HOUR <= int(now_ms)
        and ts >= abs_minutes_to_ms(
            (history_start_day - __import__('datetime').timedelta(days=8))
            .toordinal() * MINUTES)
    }
    state.coinbase_through_ms = max(state.coinbase_rows) \
        if state.coinbase_rows else None
    # Daily bars through yesterday (only complete days known at now).
    now_day = abs_to_date(ms_to_abs_minutes(now_ms))
    yesterday = now_day - __import__('datetime').timedelta(days=1)
    bar_start = history_start_day - __import__('datetime').timedelta(days=25)
    recent_day = now_day - __import__('datetime').timedelta(
        days=int(config.recent_kline_days))
    daily_bars, daily_marks, recent_opens = load_stored_daily(
        paths, bar_start, yesterday, now_ms=now_ms,
        recent_opens_from_day=recent_day)
    state.daily_bars = daily_bars
    state.daily_marks = daily_marks
    state.recent_opens = recent_opens
    state.kline_through_ms = max(recent_opens) if recent_opens else None
    return state


# ------------------------------------------------------------------ REST top-up


def _validate_funding_payload(payload) -> dict[int, float]:
    if not isinstance(payload, list):
        raise SchemaError('fundingRate payload is not a list')
    out: dict[int, float] = {}
    for item in payload:
        if not isinstance(item, dict):
            raise SchemaError('fundingRate row is not an object')
        if 'fundingTime' not in item or 'fundingRate' not in item:
            raise SchemaError('fundingRate row missing fields')
        raw_stamp = _integer(item['fundingTime'], 'fundingTime')
        rate = _number(item['fundingRate'], 'fundingRate')
        if raw_stamp < 0:
            raise SchemaError('fundingTime must be non-negative')
        if abs(rate) > FUNDING_RATE_CAP:
            raise SchemaError('fundingRate exceeds sanity cap')
        grid = int(round(raw_stamp / FUNDING_GRID_MS)) * FUNDING_GRID_MS
        if abs(raw_stamp - grid) > FUNDING_GRID_TOLERANCE_MS:
            raise SchemaError('fundingTime is off the 00/08/16 UTC grid')
        if grid in out and out[grid] != rate:
            raise SchemaError('conflicting duplicate funding settlement')
        out[grid] = rate
    return out


def topup_funding(history: HistoryState, fetcher: RetryingFetcher,
                  now_ms: int) -> None:
    old = history.funding_through_ms
    start = (int(old) + 1) if old is not None else (
        int(now_ms) - 30 * MS_DAY)
    collected: dict[int, float] = {}
    cursor = start
    guard = 0
    while cursor <= int(now_ms) and guard < 100:
        guard += 1
        payload = fetcher.get_json(FUNDING_URL, {
            'symbol': 'BTCUSDT', 'startTime': int(cursor),
            'endTime': int(now_ms), 'limit': 1000,
        })
        parsed = _validate_funding_payload(payload)
        if not parsed:
            break
        useful = {grid: rate for grid, rate in parsed.items()
                  if grid <= int(now_ms)}
        for grid, rate in useful.items():
            if grid in collected and collected[grid] != rate:
                raise SchemaError('conflicting duplicate funding settlement')
            collected[grid] = rate
        if len(payload) < 1000:
            break
        raw_stamps = [
            _integer(item['fundingTime'], 'fundingTime')
            for item in payload if isinstance(item, dict)
            and 'fundingTime' in item]
        last_stamp = max(raw_stamps) if raw_stamps else cursor
        next_cursor = max(cursor + 1, int(last_stamp) + 1)
        if next_cursor <= cursor:
            break
        cursor = next_cursor
    if collected:
        history.funding_rates.update(collected)
        history.funding_through_ms = max(
            history.funding_rates) if history.funding_rates else None


def _validate_ratio_payload(payload, *, url: str, now_ms: int) -> dict[int, float]:
    if not isinstance(payload, list):
        raise SchemaError(f'{url} payload is not a list')
    out: dict[int, float] = {}
    for item in payload:
        if not isinstance(item, dict):
            raise SchemaError(f'{url} row is not an object')
        if 'timestamp' not in item or 'longShortRatio' not in item:
            raise SchemaError(f'{url} row missing fields')
        ts = _integer(item['timestamp'], 'timestamp')
        ratio = _number(item['longShortRatio'], 'longShortRatio')
        if ts < 0 or ts % METRIC_GRID_MS != 0:
            raise SchemaError(f'{url} timestamp is off the 5m grid')
        if ratio <= 0.0:
            raise SchemaError(f'{url} ratio must be positive')
        if ts > int(now_ms):
            continue
        if ts in out and out[ts] != ratio:
            raise SchemaError(f'{url} conflicting duplicate timestamp')
        out[ts] = ratio
    return out


def _fetch_ratio_endpoint(fetcher: RetryingFetcher, url: str,
                          start_ms: int, now_ms: int) -> dict[int, float]:
    cursor = int(start_ms)
    out: dict[int, float] = {}
    guard = 0
    while cursor <= int(now_ms) and guard < 250:
        guard += 1
        payload = fetcher.get_json(url, {
            'symbol': 'BTCUSDT', 'period': '5m', 'limit': 500,
            'startTime': int(cursor), 'endTime': int(now_ms),
        })
        parsed = _validate_ratio_payload(payload, url=url, now_ms=now_ms)
        if not parsed:
            break
        out.update(parsed)
        last_ts = max(parsed)
        if len(payload) < 500 or last_ts >= int(now_ms):
            break
        next_cursor = last_ts + METRIC_GRID_MS
        if next_cursor <= cursor:
            break
        cursor = next_cursor
    return out


def topup_metrics(history: HistoryState, fetcher: RetryingFetcher,
                  now_ms: int) -> None:
    old = history.metrics_through_ms
    if old is not None:
        desired_start = int(old) + METRIC_GRID_MS
    else:
        desired_start = int(now_ms) - 29 * MS_DAY
    earliest_served = int(now_ms) - 29 * MS_DAY
    request_start = max(desired_start, earliest_served)
    if old is not None and request_start > int(old) + METRIC_GRID_MS:
        history.add_gap('ratios', int(old) + METRIC_GRID_MS, request_start)
    if request_start > int(now_ms):
        return
    # Align to the first 5m boundary at or after request_start.
    start = ((int(request_start) + METRIC_GRID_MS - 1)
             // METRIC_GRID_MS) * METRIC_GRID_MS
    if start > int(now_ms):
        return
    top = _fetch_ratio_endpoint(fetcher, TOP_POSITION_URL, start, now_ms)
    glob = _fetch_ratio_endpoint(fetcher, GLOBAL_ACCOUNT_URL, start, now_ms)
    all_ts = sorted(set(top) | set(glob))
    if all_ts:
        earliest_rest = all_ts[0]
        if earliest_rest > int(start) + METRIC_GRID_MS:
            history.add_gap('ratios', int(start), int(earliest_rest))
    rows = {
        ts: (top.get(ts), glob.get(ts))
        for ts in all_ts
    }
    if rows:
        history.metrics_raw.update(rows)
        history.metrics_through_ms = max(history.metrics_raw)


def _validate_spot_klines(payload, *, now_ms: int) -> dict[int, float]:
    if not isinstance(payload, list):
        raise SchemaError('spot klines payload is not a list')
    out: dict[int, float] = {}
    for row in payload:
        if not isinstance(row, list) or len(row) < 11:
            raise SchemaError('spot kline row has unexpected shape')
        open_time = _integer(row[0], 'open_time')
        open_ = _number(row[1], 'open')
        high = _number(row[2], 'high')
        low = _number(row[3], 'low')
        close = _number(row[4], 'close')
        volume = _number(row[5], 'volume')
        close_time = _integer(row[6], 'close_time')
        quote_volume = _number(row[7], 'quote_volume')
        taker_buy = _number(row[9], 'taker_buy_volume')
        if open_time < 0 or open_time % MS_HOUR != 0:
            raise SchemaError('spot open_time is off the hourly grid')
        if close_time != open_time + MS_HOUR - 1:
            raise SchemaError('spot close_time does not match truncated hour')
        if not (open_ > 0.0 and low > 0.0 and low <= min(open_, close)
                and high >= max(open_, close) and close > 0.0):
            raise SchemaError('spot OHLC row out of range')
        if not (volume >= 0.0 and quote_volume >= 0.0
                and taker_buy >= 0.0 and taker_buy <= volume):
            raise SchemaError('spot volume row out of range')
        if close_time <= int(now_ms):
            out[open_time] = close
    return out


def topup_spot(history: HistoryState, fetcher: RetryingFetcher,
               now_ms: int) -> None:
    old = history.spot_through_ms
    if old is not None:
        cursor = int(old) + MS_HOUR
    else:
        cursor = ((int(now_ms) // MS_HOUR) * MS_HOUR) - 8 * MS_DAY
    earliest_window = int(now_ms) - max(
        int(history.config.raw_days), 8) * MS_DAY
    if cursor < earliest_window:
        cursor = ((earliest_window + MS_HOUR - 1) // MS_HOUR) * MS_HOUR
    collected: dict[int, float | None] = {}
    guard = 0
    while cursor <= int(now_ms) and guard < 100:
        guard += 1
        payload = fetcher.get_json(SPOT_KLINES_URL, {
            'symbol': 'BTCUSDT', 'interval': '1h',
            'startTime': int(cursor), 'endTime': int(now_ms),
            'limit': 1000,
        })
        parsed = _validate_spot_klines(payload, now_ms=now_ms)
        if not payload:
            break
        last_open = _integer(payload[-1][0], 'open_time')
        for ts, close in parsed.items():
            if ts >= cursor:
                collected[ts] = close
        if len(payload) < 1000:
            break
        next_cursor = max(cursor + MS_HOUR, int(last_open) + MS_HOUR)
        if next_cursor <= cursor:
            break
        cursor = next_cursor
    if collected:
        history.spot_rows.update(collected)
        history.spot_through_ms = max(history.spot_rows) \
            if history.spot_rows else None


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000.0,
                                  tz=timezone.utc).strftime(
                                      '%Y-%m-%dT%H:%M:%SZ')


def _validate_coinbase(payload, *, now_ms: int) -> dict[int, float]:
    if not isinstance(payload, list):
        raise SchemaError('coinbase payload is not a list')
    out: dict[int, float] = {}
    for row in payload:
        if not isinstance(row, list) or len(row) != 6:
            raise SchemaError('coinbase candle row has unexpected shape')
        seconds = _integer(row[0], 'coinbase time')
        low = _number(row[1], 'coinbase low')
        high = _number(row[2], 'coinbase high')
        open_ = _number(row[3], 'coinbase open')
        close = _number(row[4], 'coinbase close')
        volume = _number(row[5], 'coinbase volume')
        ts_ms = seconds * 1000
        if ts_ms < 0 or ts_ms % MS_HOUR != 0:
            raise SchemaError('coinbase timestamp is off the hourly grid')
        if not (low > 0.0 and low <= min(open_, close)
                and high >= max(open_, close) and close > 0.0):
            raise SchemaError('coinbase OHLC row out of range')
        if volume < 0.0:
            raise SchemaError('coinbase volume is negative')
        if ts_ms + MS_HOUR <= int(now_ms):
            out[ts_ms] = close
    return out


def topup_coinbase(history: HistoryState, fetcher: RetryingFetcher,
                   now_ms: int) -> None:
    old = history.coinbase_through_ms
    if old is not None:
        cursor = int(old) + MS_HOUR
    else:
        cursor = ((int(now_ms) // MS_HOUR) * MS_HOUR) - 8 * MS_DAY
    earliest_window = int(now_ms) - max(
        int(history.config.raw_days), 8) * MS_DAY
    if cursor < earliest_window:
        cursor = ((earliest_window + MS_HOUR - 1) // MS_HOUR) * MS_HOUR
    collected: dict[int, float] = {}
    guard = 0
    while cursor <= int(now_ms) and guard < 100:
        guard += 1
        end = min(int(now_ms), cursor + 299 * MS_HOUR)
        payload = fetcher.get_json(COINBASE_URL, {
            'granularity': 3600, 'start': _iso(cursor), 'end': _iso(end),
        })
        parsed = _validate_coinbase(payload, now_ms=now_ms)
        collected.update({ts: val for ts, val in parsed.items() if ts >= cursor})
        if end >= int(now_ms):
            break
        cursor = end + MS_HOUR
    if collected:
        history.coinbase_rows.update(collected)
        history.coinbase_through_ms = max(history.coinbase_rows) \
            if history.coinbase_rows else None


def _validate_kline_payload(payload, *, now_ms: int
                            ) -> tuple[dict[int, tuple[float, float, float,
                                                       float, float, float]],
                                       int | None]:
    if not isinstance(payload, list):
        raise SchemaError('klines payload is not a list')
    out: dict[int, tuple[float, float, float, float, float, float]] = {}
    last_open: int | None = None
    for row in payload:
        if not isinstance(row, list) or len(row) < 8:
            raise SchemaError('kline row has unexpected shape')
        open_time = _integer(row[0], 'open_time')
        open_ = _number(row[1], 'open')
        high = _number(row[2], 'high')
        low = _number(row[3], 'low')
        close = _number(row[4], 'close')
        volume = _number(row[5], 'volume')
        close_time = _integer(row[6], 'close_time')
        quote_volume = _number(row[7], 'quote_volume')
        if open_time < 0 or open_time % MS_MINUTE != 0:
            raise SchemaError('kline open_time is off the minute grid')
        if close_time != open_time + MS_MINUTE - 1:
            raise SchemaError('kline close_time mismatch')
        if not (low > 0.0 and low <= min(open_, close)
                and high >= max(open_, close) and close > 0.0):
            raise SchemaError('kline OHLC out of range')
        if volume < 0.0 or quote_volume < 0.0:
            raise SchemaError('kline volume out of range')
        last_open = open_time if last_open is None else max(last_open,
                                                            open_time)
        if open_time + MS_MINUTE <= int(now_ms):
            out[open_time] = (open_, high, low, close, volume, quote_volume)
    return out, last_open


def _fetch_klines_range(fetcher: RetryingFetcher, start_ms: int, end_ms: int,
                        now_ms: int) -> dict[int, tuple[float, float, float,
                                                        float, float, float]]:
    rows: dict[int, tuple[float, float, float, float, float, float]] = {}
    cursor = int(start_ms)
    guard = 0
    while cursor <= int(end_ms) and guard < 300:
        guard += 1
        payload = fetcher.get_json(KLINES_URL, {
            'symbol': 'BTCUSDT', 'interval': '1m',
            'startTime': int(cursor), 'endTime': int(end_ms),
            'limit': 1500,
        })
        parsed, last_open = _validate_kline_payload(payload, now_ms=now_ms)
        rows.update({ts: val for ts, val in parsed.items() if ts >= cursor})
        if not payload or last_open is None:
            break
        if len(payload) < 1500:
            break
        next_cursor = max(cursor + MS_MINUTE, int(last_open) + MS_MINUTE)
        if next_cursor <= cursor:
            break
        cursor = next_cursor
    return rows


def _merge_klines(history: HistoryState,
                  rows: dict[int, tuple[float, float, float, float, float,
                                        float]]) -> None:
    if not rows:
        return
    grouped: dict[int, dict[int, tuple[float, float, float, float]]] = {}
    for ts, (o, h, l, c, _v, _qv) in rows.items():
        abs_m = ms_to_abs_minutes(ts)
        day_ord = abs_m // MINUTES
        minute = abs_m % MINUTES
        history.recent_opens[int(ts)] = float(o)
        grouped.setdefault(day_ord, {})[minute] = (
            float(o), float(h), float(l), float(c))
    for day_ord, minutes in grouped.items():
        if 0 in minutes:
            history.daily_marks[day_ord] = minutes[0][0]
        if len(minutes) == MINUTES and all(m in minutes
                                           for m in range(MINUTES)):
            first = minutes[0]
            last = minutes[MINUTES - 1]
            high = max(v[1] for v in minutes.values())
            low = min(v[2] for v in minutes.values())
            history.daily_bars[day_ord] = (
                float(first[0]), float(high), float(low), float(last[3]))
    history.kline_through_ms = max(
        history.kline_through_ms or 0, max(rows))


def topup_klines(history: HistoryState, fetcher: RetryingFetcher,
                 now_ms: int, *, needed_ms: list[int] | None = None,
                 config=None) -> None:
    config = config or history.config
    old = history.kline_through_ms
    window_start = int(now_ms) - int(config.recent_kline_days) * MS_DAY
    if old is not None and int(old) + MS_MINUTE >= window_start:
        base_start = int(old) + MS_MINUTE
    else:
        if old is not None and int(old) + MS_MINUTE < window_start:
            history.add_gap('klines', int(old) + MS_MINUTE, window_start)
        base_start = window_start
    rows: dict[int, tuple[float, float, float, float, float, float]] = {}
    if base_start <= int(now_ms):
        rows.update(_fetch_klines_range(fetcher, base_start, int(now_ms),
                                        now_ms))
    # Ensure exact entry/exit minutes are available if outside the main window.
    missing = sorted({
        int(ts) for ts in (needed_ms or [])
        if int(ts) + MS_MINUTE <= int(now_ms)
        and int(ts) not in history.recent_opens
        and int(ts) not in rows
    })
    for ts in missing:
        rows.update(_fetch_klines_range(fetcher, ts, ts, now_ms))
    _merge_klines(history, rows)


def topup_all(history: HistoryState, fetcher: RetryingFetcher, clock,
              now_ms: int, *, needed_ms: list[int] | None = None
              ) -> dict[str, dict]:
    statuses: dict[str, dict] = {}
    tasks = (
        ('funding', lambda: topup_funding(history, fetcher, now_ms)),
        ('metrics', lambda: topup_metrics(history, fetcher, now_ms)),
        ('spot', lambda: topup_spot(history, fetcher, now_ms)),
        ('coinbase', lambda: topup_coinbase(history, fetcher, now_ms)),
        ('klines', lambda: topup_klines(history, fetcher, now_ms,
                                        needed_ms=needed_ms)),
    )
    for name, action in tasks:
        try:
            action()
        except FetchError as exc:
            statuses[name] = {
                'ok': False, 'error_type': 'input_unavailable',
                'message': str(exc),
            }
        except (SchemaError, ValueError) as exc:
            statuses[name] = {
                'ok': False, 'error_type': 'input_invalid',
                'message': str(exc),
            }
        else:
            statuses[name] = {'ok': True}
    return statuses


# ------------------------------------------------------------------ live data view


@dataclass
class LiveData:
    funding_rates: dict[int, float]
    metrics_ts: np.ndarray
    metrics_cols: dict[str, np.ndarray]
    coinbase_rows: dict[int, float | None]
    spot_rows: dict[int, float | None]
    daily_bars: dict[int, tuple[float, float, float, float]]
    daily_marks: dict[int, float]
    recent_opens: dict[int, float]

    @classmethod
    def from_history(cls, history: HistoryState) -> 'LiveData':
        ts = np.asarray(sorted(history.metrics_raw), dtype=np.int64)
        top = np.empty(ts.size, dtype=np.float64)
        glob = np.empty(ts.size, dtype=np.float64)
        for i, stamp in enumerate(ts.tolist()):
            a, b = history.metrics_raw[stamp]
            top[i] = float('nan') if a is None else float(a)
            glob[i] = float('nan') if b is None else float(b)
        return cls(
            funding_rates=dict(history.funding_rates),
            metrics_ts=ts,
            metrics_cols={
                'sum_toptrader_long_short_ratio': top,
                'count_long_short_ratio': glob,
            },
            coinbase_rows=dict(history.coinbase_rows),
            spot_rows=dict(history.spot_rows),
            daily_bars=dict(history.daily_bars),
            daily_marks=dict(history.daily_marks),
            recent_opens=dict(history.recent_opens),
        )


def fetch_server_time(fetcher: RetryingFetcher) -> int:
    payload = fetcher.get_json(TIME_URL, {})
    if not isinstance(payload, dict) or 'serverTime' not in payload:
        raise SchemaError('Binance time payload unexpected')
    return _integer(payload['serverTime'], 'serverTime')


__all__ = [
    'COINBASE_URL', 'COINBASE_FILE', 'FUNDING_URL', 'GENERIC_USER_AGENT',
    'GLOBAL_ACCOUNT_URL', 'KLINES_URL', 'LiveData', 'RetryingFetcher',
    'SPOT_KLINES_URL', 'SystemClock', 'TIME_URL', 'TOP_POSITION_URL',
    'UrllibTransport', 'fetch_server_time', 'load_stored_coinbase',
    'load_stored_daily', 'load_stored_funding', 'load_stored_init_raw',
    'load_stored_metrics', 'load_stored_spot', 'topup_all',
    'topup_coinbase', 'topup_funding', 'topup_klines', 'topup_metrics',
    'topup_spot',
]
