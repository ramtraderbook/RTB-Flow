"""Stage checksum-verified Binance Futures aggTrades and OI for the WFO smoke.

Use an empty absolute system TEMP directory outside the checkout. The smoke
provides execution evidence only, not production or promotion evidence.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import io
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import httpx
import pandas as pd
from backend.backtest.data_downloader import DataDownloader

BASE = 'https://data.binance.vision/data/futures/um/daily/aggTrades/BTCUSDT'
DAYS = ('2026-03-01', '2026-03-02', '2026-03-03')
METRICS_BASE = 'https://data.binance.vision/data/futures/um/daily/metrics/BTCUSDT'


def validate_data_root(root: Path) -> Path:
    if not root.is_absolute() or not root.is_dir():
        raise ValueError('data dir must be an existing absolute directory')
    temp = Path(tempfile.gettempdir()).resolve(strict=True)
    current = root
    while current != current.parent:
        stat = current.lstat()
        if current.is_symlink() or getattr(stat, 'st_file_attributes', 0) & 0x400:
            raise ValueError('reparse or symlink destination')
        current = current.parent
    resolved = root.resolve(strict=True)
    if resolved == temp or not resolved.is_relative_to(temp) or any(root.iterdir()):
        raise ValueError('data dir must be empty and contained in system temp')
    if resolved.is_relative_to(ROOT.resolve()):
        raise ValueError('operational destination')
    return resolved


def stage_oi_day(day: str, archive: bytes, expected_sha256: str, data_root: Path) -> None:
    name = f'BTCUSDT-metrics-{day}.zip'
    digest = hashlib.sha256(archive).hexdigest()
    if not re.fullmatch(r'[0-9a-f]{64}', expected_sha256) or digest != expected_sha256:
        raise ValueError(f'checksum mismatch: {name}')
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        csv_name = name.replace('.zip', '.csv')
        if zf.namelist() != [csv_name]:
            raise ValueError(f'unexpected archive contents: {name}')
        with zf.open(csv_name) as source:
            raw = pd.read_csv(source)
    if len(raw) != 288 or not {'create_time', 'symbol', 'sum_open_interest'} <= set(raw.columns):
        raise ValueError(f'invalid metrics columns or count: {name}')
    if not raw['create_time'].str.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}', na=False).all():
        raise ValueError(f'invalid metrics UTC timestamp: {name}')
    times = pd.to_datetime(raw['create_time'], format='%Y-%m-%d %H:%M:%S', utc=True, errors='raise')
    expected = pd.date_range(day, periods=288, freq='5min', tz='UTC')
    values = pd.to_numeric(raw['sum_open_interest'], errors='raise').astype('float64')
    if not (times.reset_index(drop=True).equals(pd.Series(expected)) and
            raw['symbol'].eq('BTCUSDT').all() and ((values > 0) & (values < float('inf'))).all()):
        raise ValueError(f'invalid metrics data: {name}')
    target = data_root / 'btcusdt' / 'oi_history' / f'{day}.parquet'
    if target.exists():
        raise ValueError(f'refusing existing data: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame({'timestamp': (times.dt.as_unit('ns').astype('int64') // 1_000_000).astype('int64'),
                          'sum_open_interest': values})
    frame.to_parquet(target, index=False)
    if not pd.read_parquet(target).equals(frame):
        raise ValueError(f'metrics parquet validation failed: {target}')
    print(f'{name} sha256={digest} rows={len(frame)}', flush=True)


def stage_day(day: str, archive: bytes, expected_sha256: str, data_root: Path) -> None:
    """Verify input and pass exactly these bytes to the canonical downloader."""
    day_date = dt.date.fromisoformat(day)
    name = f'BTCUSDT-aggTrades-{day}.zip'
    digest = hashlib.sha256(archive).hexdigest()
    if not re.fullmatch(r'[0-9a-f]{64}', expected_sha256) or digest != expected_sha256:
        raise ValueError(f'checksum mismatch: {name}')
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        csv_name = name.replace('.zip', '.csv')
        if zf.namelist() != [csv_name]:
            raise ValueError(f'unexpected archive contents: {name}')
        with zf.open(csv_name) as source:
            raw = pd.read_csv(source, low_memory=False)
    required = ('agg_trade_id', 'price', 'quantity', 'first_trade_id', 'last_trade_id', 'transact_time', 'is_buyer_maker')
    if raw.empty or any(col not in raw for col in required) or raw[list(required)].isna().any().any():
        raise ValueError(f'empty or invalid columns: {name}')
    ts = pd.to_numeric(raw['transact_time'], errors='raise')
    start = int(dt.datetime.combine(day_date, dt.time(), tzinfo=dt.timezone.utc).timestamp() * 1000)
    if not ((ts >= start) & (ts < start + 86400000) & (ts % 1 == 0)).all():
        raise ValueError(f'timestamp outside UTC day: {name}')
    for col in ('price', 'quantity'):
        values = pd.to_numeric(raw[col], errors='raise')
        if not ((values > 0) & (values < float('inf'))).all():
            raise ValueError(f'invalid {col}: {name}')
    if not raw['is_buyer_maker'].isin([True, False]).all():
        raise ValueError(f'invalid buyer maker: {name}')
    target = data_root / 'btcusdt' / 'aggTrades' / f'{day}.parquet'
    if target.exists():
        raise ValueError(f'refusing existing data: {target}')

    # DataDownloader owns the CSV normalization, ordering, types and atomic write.
    # Its HTTP transport receives only the already verified bytes, never redownloads.
    def respond(request):
        if str(request.url) != f'{BASE}/{name}':
            raise ValueError(f'unexpected downloader URL: {request.url}')
        return httpx.Response(200, content=archive, request=request)

    real_client = httpx.AsyncClient
    def verified_client(*args, **kwargs):
        return real_client(transport=httpx.MockTransport(respond), trust_env=False)

    with patch('backend.backtest.data_downloader.httpx.AsyncClient', verified_client):
        result = asyncio.run(DataDownloader(data_dir=str(data_root)).download_agg_trades(day, day))
    if result['days_downloaded'] != 1 or result['total_trades'] != len(raw):
        raise ValueError(f'canonical conversion failed: {result}')
    converted = pd.read_parquet(target)
    expected = raw[list(required)].rename(columns={'transact_time': 'timestamp'}).copy()
    for col in ('price', 'quantity'):
        expected[col] = expected[col].astype('float64')
    for col in ('agg_trade_id', 'first_trade_id', 'last_trade_id', 'timestamp'):
        expected[col] = expected[col].astype('int64')
    expected['is_buyer_maker'] = expected['is_buyer_maker'].astype(bool)
    expected.sort_values('timestamp', inplace=True)
    expected.reset_index(drop=True, inplace=True)
    if (not converted.equals(expected) or not converted['timestamp'].is_monotonic_increasing
            or int(converted['timestamp'].min()) != int(ts.min())
            or int(converted['timestamp'].max()) != int(ts.max())):
        raise ValueError(f'parquet content/row/time validation failed: {target}')
    print(f'{name} sha256={digest} parquet_sha256={hashlib.sha256(target.read_bytes()).hexdigest()} '
          f'rows={len(converted)} min_ms={converted.timestamp.min()} max_ms={converted.timestamp.max()}', flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description='Stage checksum-verified Binance Futures aggTrades and OI for the isolated WFO smoke.'
    )
    parser.add_argument('--data-dir', required=True, type=Path,
                        help='existing empty absolute directory under system TEMP, outside the checkout')
    data_root = validate_data_root(parser.parse_args().data_dir)
    print(f'WFO isolated data root: {data_root}; no signal evidence', flush=True)
    with httpx.Client(timeout=300.0, follow_redirects=False, trust_env=False) as client:
        for day in DAYS:
            name = f'BTCUSDT-aggTrades-{day}.zip'
            checksum_response = client.get(f'{BASE}/{name}.CHECKSUM')
            checksum_response.raise_for_status()
            match = re.fullmatch(r'\s*([0-9a-fA-F]{64})\s+\*?([^\s]+)\s*', checksum_response.text)
            if not match or match.group(2) != name:
                raise ValueError(f'invalid published checksum: {name}')
            response = client.get(f'{BASE}/{name}')
            response.raise_for_status()
            stage_day(day, response.content, match.group(1).lower(), data_root)
            metrics_name = f'BTCUSDT-metrics-{day}.zip'
            checksum_response = client.get(f'{METRICS_BASE}/{metrics_name}.CHECKSUM')
            checksum_response.raise_for_status()
            match = re.fullmatch(r'\s*([0-9a-fA-F]{64})\s+\*?([^\s]+)\s*', checksum_response.text)
            if not match or match.group(2) != metrics_name:
                raise ValueError(f'invalid published checksum: {metrics_name}')
            response = client.get(f'{METRICS_BASE}/{metrics_name}')
            response.raise_for_status()
            stage_oi_day(day, response.content, match.group(1).lower(), data_root)


if __name__ == '__main__':
    main()
