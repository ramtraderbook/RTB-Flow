"""Offline staging of verified BTCUSDT archives, 2026-09-24 through 10-01.

Supply an absolute source directory containing verified-download-receipt.json and
its 24 ZIPs, the receipt's SHA-256, and an empty absolute system-TEMP data root.
No network access or Replay is performed. A manifest is written only on success;
without it, any partial output is unusable and must not be consumed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import pandas as pd
from results.rust_engine.stage_windows_wfo_inputs import stage_day, validate_data_root

DAYS = tuple((dt.date(2026, 9, 24) + dt.timedelta(days=i)).isoformat() for i in range(8))
STEMS = {'aggTrades': 'aggTrades', 'metrics': 'metrics', 'klines_1m': '1m'}
KLINES = ['open_time', 'open', 'high', 'low', 'close', 'volume', 'close_time',
          'quote_volume', 'count', 'taker_buy_volume', 'taker_buy_quote_volume', 'ignore']
METRICS = ['create_time', 'symbol', 'sum_open_interest', 'sum_open_interest_value',
           'count_toptrader_long_short_ratio', 'sum_toptrader_long_short_ratio',
           'count_long_short_ratio', 'sum_taker_long_short_vol_ratio']
AGG = ['agg_trade_id', 'price', 'quantity', 'first_trade_id', 'last_trade_id', 'transact_time', 'is_buyer_maker']


def digest(b):
    return hashlib.sha256(b).hexdigest()


def csv_frame(day, archive, family, columns):
    name = f'BTCUSDT-{STEMS[family]}-{day}.csv'
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        if z.namelist() != [name]:
            raise ValueError(f'unexpected archive contents: {name}')
        with z.open(name) as f:
            frame = pd.read_csv(f, low_memory=False)
    if list(frame.columns) != columns or frame.empty or frame.isna().any().any():
        raise ValueError(f'invalid CSV schema: {name}')
    return frame


def write_frame(root, family, day, frame):
    path = root / 'btcusdt' / family / f'{day}.parquet'
    if path.exists():
        raise ValueError(f'existing output: {path}')
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False)
    if not pd.read_parquet(path).equals(frame):
        raise ValueError(f'parquet verification failed: {path}')


def stage_metrics(day, archive, data_root):
    raw = csv_frame(day, archive, 'metrics', METRICS)
    if not raw.create_time.str.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}', na=False).all():
        raise ValueError('invalid metrics timestamps')
    raw = raw.sort_values('create_time', kind='mergesort').reset_index(drop=True)
    times = pd.to_datetime(raw.create_time, format='%Y-%m-%d %H:%M:%S', utc=True, errors='raise')
    expected = pd.Series(pd.date_range(day, periods=288, freq='5min', tz='UTC'))
    values = pd.to_numeric(raw.sum_open_interest, errors='raise').astype('float64')
    if not times.equals(expected) or not raw.symbol.eq('BTCUSDT').all() or not ((values > 0) & (values < float('inf'))).all():
        raise ValueError('invalid metrics grid or values')
    frame = pd.DataFrame({'timestamp': (times.dt.as_unit('ns').astype('int64') // 1_000_000).astype('int64'), 'sum_open_interest': values})
    write_frame(data_root, 'oi_history', day, frame)


def stage_klines(day, archive, root):
    frame = csv_frame(day, archive, 'klines_1m', KLINES)
    for c in ('open_time', 'close_time', 'count'):
        v = pd.to_numeric(frame[c], errors='raise')
        if not ((v >= 0) & (v % 1 == 0) & (v < 2**63)).all():
            raise ValueError(f'invalid kline {c}')
        frame[c] = v.astype('int64')
    for c in ('open', 'high', 'low', 'close', 'volume', 'quote_volume', 'taker_buy_volume', 'taker_buy_quote_volume'):
        frame[c] = pd.to_numeric(frame[c], errors='raise').astype('float64')
        if not ((frame[c] >= 0) & (frame[c] < float('inf'))).all():
            raise ValueError(f'invalid kline {c}')
    start = int(dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
    if (len(frame) != 1440 or frame.open_time.tolist() != list(range(start, start + 86400000, 60000))
        or not (frame.close_time == frame.open_time + 59999).all()
        or not (frame[['open', 'high', 'low', 'close']] > 0).all().all()
        or not ((frame.high >= frame[['open', 'close', 'low']].max(axis=1)) & (frame.low <= frame[['open', 'close']].min(axis=1))).all()
        or not ((frame.taker_buy_volume <= frame.volume) & (frame.taker_buy_quote_volume <= frame.quote_volume)).all()):
        raise ValueError('invalid kline grid or ranges')
    write_frame(root, 'klines_1m', day, frame.drop(columns='ignore').rename(columns={'count': 'trades'}))


def validate_agg(day, archive):
    raw = csv_frame(day, archive, 'aggTrades', AGG)
    for c in ('agg_trade_id', 'first_trade_id', 'last_trade_id', 'transact_time'):
        v = pd.to_numeric(raw[c], errors='raise')
        if not ((v >= 0) & (v < 2**63) & (v % 1 == 0)).all():
            raise ValueError(f'invalid agg {c}')
        raw[c] = v.astype('int64')
    if (not raw.agg_trade_id.is_monotonic_increasing or raw.agg_trade_id.duplicated().any()
        or not raw.transact_time.is_monotonic_increasing
        or not (raw.first_trade_id <= raw.last_trade_id).all()):
        raise ValueError('invalid agg ordering or IDs')
    return int(raw.agg_trade_id.iloc[0]), int(raw.agg_trade_id.iloc[-1])


def run(source, receipt_sha, data_root):
    if not source.is_absolute() or not source.is_dir():
        raise ValueError('source dir must be an absolute directory')
    current = source
    while current != current.parent:
        stat = current.lstat()
        if current.is_symlink() or getattr(stat, 'st_file_attributes', 0) & 0x400:
            raise ValueError('reparse or symlink source')
        current = current.parent
    source = source.resolve(strict=True)
    temp = Path(tempfile.gettempdir()).resolve(strict=True)
    if source == temp or not source.is_relative_to(temp) or source.is_relative_to(ROOT.resolve()):
        raise ValueError('source dir must be isolated under system temp')
    root = validate_data_root(data_root)
    if source == root or source.is_relative_to(root) or root.is_relative_to(source):
        raise ValueError('source and destination must be separate')
    if not re.fullmatch(r'[0-9a-f]{64}', receipt_sha):
        raise ValueError('invalid receipt sha256')
    receipt_path = source / 'verified-download-receipt.json'
    if receipt_path.is_symlink() or getattr(receipt_path.lstat(), 'st_file_attributes', 0) & 0x400:
        raise ValueError('reparse or symlink receipt')
    receipt_bytes = receipt_path.read_bytes()
    if digest(receipt_bytes) != receipt_sha:
        raise ValueError('receipt checksum mismatch')
    receipt = json.loads(receipt_bytes)
    if (not re.fullmatch(r'[0-9a-f]{64}', receipt.get('inventory_sha256', ''))
        or receipt.get('canonical_parquet_prepared') is not False or receipt.get('replay_executed') is not False):
        raise ValueError('invalid receipt metadata')
    entries = receipt.get('objects')
    if not isinstance(entries, list) or len(entries) != 24:
        raise ValueError('invalid receipt inventory')
    indexed = {}
    for e in entries:
        if not isinstance(e, dict) or e.get('date') not in DAYS or e.get('type') not in STEMS:
            raise ValueError('invalid receipt entry')
        day, family = e['date'], e['type']
        name = f'BTCUSDT-{STEMS[family]}-{day}.zip'
        key = (day, family)
        if (key in indexed or e.get('file') != name or e.get('archive_verified') is not True
            or e.get('status') != 200 or type(e.get('archive_bytes')) is not int or e['archive_bytes'] <= 0
            or not re.fullmatch(r'[0-9a-f]{64}', e.get('sha256', ''))):
            raise ValueError('invalid or duplicate receipt entry')
        indexed[key] = e
    if sum(e['archive_bytes'] for e in entries) != receipt.get('total_bytes'):
        raise ValueError('receipt size mismatch')
    manifest = {'receipt_sha256': receipt_sha, 'inventory_sha256': receipt['inventory_sha256'], 'files': [], 'agg_boundaries': []}
    previous = None
    for day in DAYS:
        for family in STEMS:
            e = indexed[(day, family)]
            path = source / e['file']
            if (path.is_symlink() or not path.is_file()
                or getattr(path.lstat(), 'st_file_attributes', 0) & 0x400):
                raise ValueError(f'invalid archive path: {path.name}')
            archive = path.read_bytes()
            if len(archive) != e['archive_bytes'] or digest(archive) != e['sha256']:
                raise ValueError(f'archive checksum/size mismatch: {path.name}')
            if family == 'aggTrades':
                first, last = validate_agg(day, archive)
                if previous is not None:
                    manifest['agg_boundaries'].append({'day': day, 'previous_last': previous, 'first': first, 'contiguous': first == previous + 1})
                    if first != previous + 1:
                        print(f'noncontiguous agg boundary {day}: {previous} -> {first}', flush=True)
                previous = last
                stage_day(day, archive, e['sha256'], root)
                output = 'aggTrades'
            elif family == 'metrics':
                stage_metrics(day, archive, root)
                output = 'oi_history'
            else:
                stage_klines(day, archive, root)
                output = 'klines_1m'
            out = root / 'btcusdt' / output / f'{day}.parquet'
            manifest['files'].append({'path': out.relative_to(root).as_posix(), 'sha256': digest(out.read_bytes()), 'source_sha256': e['sha256']})
    encoded = (json.dumps(manifest, sort_keys=True, separators=(',', ':')) + '\n').encode()
    pending = root / 'staging-manifest.pending'
    with pending.open('xb') as f:
        f.write(encoded)
        f.flush()
        os.fsync(f.fileno())
    os.replace(pending, root / 'staging-manifest.json')
    print(f'ready manifest sha256={digest(encoded)} files={len(manifest["files"])}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, required=True, help='absolute offline archive directory')
    parser.add_argument('--receipt-sha256', required=True, help='SHA-256 of verified-download-receipt.json')
    parser.add_argument('--data-dir', type=Path, required=True, help='empty absolute isolated system TEMP directory')
    args = parser.parse_args()
    try:
        run(args.source_dir, args.receipt_sha256, args.data_dir)
    except Exception as exc:
        print(f'staging failed: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
