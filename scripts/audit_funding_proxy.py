#!/usr/bin/env python
"""Offline per-BTC funding proxy diagnostic, not a PnL or fidelity certification.

Missing marks or boundary minutes are reported, never filled. The proxy is the
last 1m close before the snapped 8h boundary, not a settlement mark price.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from scripts.download_funding_history import _snap_to_grid, snap_and_validate
from backend_nautilus.backtest.funding_rates import FUNDING_GRID_MS

MINUTE_MS = 60_000
DAY_MS = 86_400_000
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def finite(value: Any, name: str, positive: bool = False) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f'{name} must be numeric') from None
    if not math.isfinite(number) or (positive and number <= 0):
        raise ValueError(f'{name} must be finite' + (' and positive' if positive else ''))
    return number


def date_ms(value: str) -> int:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
        return (day - EPOCH.date()).days * DAY_MS
    except ValueError:
        raise ValueError('dates must be YYYY-MM-DD') from None


def audit(funding_path: Path, klines_dir: Path, start: str | None, end: str | None) -> dict[str, Any]:
    if (start is None) != (end is None):
        raise ValueError('--from and --to must be supplied together')
    bounds = None
    if start is not None and end is not None:
        first, last = date_ms(start), date_ms(end)
        if first < 0 or last < first:
            raise ValueError('date range must be nonnegative and ordered')
        bounds = (first, last + DAY_MS - FUNDING_GRID_MS)

    rows = json.loads(funding_path.read_text(encoding='utf-8'))
    if not isinstance(rows, list):
        raise ValueError('funding JSON must be an array of raw records')
    unique: dict[int, tuple[float, float | None]] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get('symbol') != 'BTCUSDT':
            raise ValueError('each funding record must have symbol BTCUSDT')
        timestamp = row.get('fundingTime')
        if type(timestamp) is not int or timestamp < 0:
            raise ValueError('fundingTime must be a nonnegative integer in milliseconds')
        rate = finite(row.get('fundingRate'), 'fundingRate')
        mark = row.get('markPrice')
        mark = None if mark is None or mark == '' else finite(mark, 'markPrice', True)
        value = (rate, mark)
        if timestamp in unique and unique[timestamp] != value:
            raise ValueError(f'conflicting funding records at {timestamp}')
        unique[timestamp] = value
    normalized = [{'fundingTime': t, 'fundingRate': rate} for t, (rate, _) in unique.items()]
    _, rejected = snap_and_validate(normalized)
    if rejected:
        raise ValueError(f'funding timestamp outside grid tolerance: {rejected[0]}')
    if bounds is not None:
        unique = {t: value for t, value in unique.items() if bounds[0] <= _snap_to_grid(t) <= bounds[1]}
    grids = {_snap_to_grid(raw) for raw in unique}
    if bounds is None and grids:
        bounds = (min(grids), max(grids))
    expected = list(range(bounds[0], bounds[1] + 1, FUNDING_GRID_MS)) if bounds else []
    missing = [grid for grid in expected if grid not in grids]
    if not klines_dir.is_dir():
        raise ValueError('klines-dir must be a directory')

    # Read only days needed by observed records, including the previous UTC day
    # for a midnight settlement. An absent file means missing minutes.
    dates = {(EPOCH + timedelta(milliseconds=grid - 1)).date() for grid in grids}
    minutes: dict[int, tuple[float, str]] = {}
    for day in sorted(dates):
        path = klines_dir / f'{day.isoformat()}.parquet'
        if not path.is_file():
            continue
        frame = pd.read_parquet(path, columns=['open_time', 'close_time', 'close'])
        for minute_start, minute_end, close in frame.itertuples(index=False, name=None):
            if (not isinstance(minute_start, int) or not isinstance(minute_end, int)
                    or minute_start < 0 or minute_start % MINUTE_MS
                    or minute_end != minute_start + MINUTE_MS - 1
                    or (EPOCH + timedelta(milliseconds=minute_start)).date() != day):
                raise ValueError(f'invalid kline boundary in {path}')
            price = finite(close, 'kline close', True)
            if minute_end in minutes:
                raise ValueError(f'duplicate kline close_time {minute_end}')
            minutes[minute_end] = (price, str(path))

    items: list[dict[str, Any]] = []
    for raw, (rate, mark) in sorted(unique.items()):
        grid = _snap_to_grid(raw)
        minute = minutes.get(grid - 1)
        price = minute[0] if minute else None
        diff = price - mark if price is not None and mark is not None else None
        error = -diff * rate if diff is not None else None
        items.append({'raw_funding_time_ms': raw, 'boundary_ms': grid,
                      'timestamp_offset_ms': raw - grid, 'symbol': 'BTCUSDT',
                      'funding_rate': rate, 'mark_price': mark, 'proxy_close': price,
                      'kline_close_time_ms': grid - 1 if minute else None,
                      'kline_file': minute[1] if minute else None,
                      'price_difference': diff, 'long_error_per_btc': error,
                      'short_error_per_btc': -error if error is not None else None})
    differences = [x['price_difference'] for x in items if x['price_difference'] is not None]
    errors = [x['long_error_per_btc'] for x in items if x['long_error_per_btc'] is not None]
    missing_mark = sum(x['mark_price'] is None for x in items)
    missing_kline = sum(x['proxy_close'] is None for x in items)
    status = 'no-data' if not items else 'partial' if missing or missing_mark or missing_kline else 'complete'
    return {'funding_json': str(funding_path), 'klines_dir': str(klines_dir),
            'coverage': {'scope': 'requested' if start is not None else 'observed',
                         'start_ms': bounds[0] if bounds else None, 'end_ms': bounds[1] if bounds else None,
                         'status': status, 'expected_windows': len(expected), 'missing_funding_windows': missing,
                         'funding_records': len(items), 'matched': len(differences),
                         'missing_mark': missing_mark, 'missing_kline': missing_kline},
            'summary': {'mean_absolute_price_difference': statistics.mean(map(abs, differences)) if differences else None,
                        'max_absolute_price_difference': max(map(abs, differences)) if differences else None,
                        'mean_long_error_per_btc': statistics.mean(errors) if errors else None,
                        'mean_absolute_error_per_btc': statistics.mean(map(abs, errors)) if errors else None},
            'settlements': items}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--funding-json', required=True, type=Path, help='Raw Binance fundingRate JSON array (read only).')
    parser.add_argument('--klines-dir', required=True, type=Path, help='Daily YYYY-MM-DD.parquet 1m files (read only).')
    parser.add_argument('--from', dest='start', help='Inclusive UTC date YYYY-MM-DD; requires --to.')
    parser.add_argument('--to', dest='end', help='Inclusive UTC date YYYY-MM-DD; requires --from.')
    args = parser.parse_args()
    try:
        result = audit(args.funding_json, args.klines_dir, args.start, args.end)
        output = json.dumps(result, indent=2, allow_nan=False)
    except (ValueError, TypeError, KeyError, OSError, OverflowError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == '__main__':
    sys.exit(main())
