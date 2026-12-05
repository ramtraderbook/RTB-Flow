"""Stage checksum-verified Binance Futures aggTrades for the real WFO smoke.

Only run in a disposable checkout. The disabled momentum_long strategy may
produce no activity; this smoke tests execution mode, not signal evidence.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import io
from pathlib import Path
import re
import sys
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import httpx
import pandas as pd
from backend.backtest.data_downloader import DataDownloader

BASE = 'https://data.binance.vision/data/futures/um/daily/aggTrades/BTCUSDT'
DAYS = ('2026-03-01', '2026-03-02', '2026-03-03')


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
    data_root = ROOT / 'data'
    print(f'WFO CLI default data root: {data_root}; disabled momentum_long: no signal evidence', flush=True)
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


if __name__ == '__main__':
    main()
