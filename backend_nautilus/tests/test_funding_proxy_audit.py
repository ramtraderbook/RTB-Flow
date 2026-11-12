import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/audit_funding_proxy.py'
GRID = 28_800_000


def row(**kwargs):
    return {'symbol': 'BTCUSDT', 'fundingTime': GRID + 8, 'fundingRate': '0.001', 'markPrice': '100', **kwargs}


def run_audit(tmp_path, rows, klines=(), args=(), unrelated=False):
    source = tmp_path / 'funding.json'
    source.write_text(json.dumps(rows), encoding='utf-8')
    directory = tmp_path / 'klines'
    directory.mkdir()
    path = directory / '1970-01-01.parquet'
    pd.DataFrame(klines, columns=['open_time', 'close_time', 'close']).to_parquet(path, index=False)
    if unrelated:
        (directory / '2000-01-01.parquet').write_bytes(b'bad parquet')
    files = [source, *directory.iterdir()]
    before = {p: p.read_bytes() for p in files}
    result = subprocess.run([sys.executable, '-B', str(SCRIPT), '--funding-json', str(source), '--klines-dir', str(directory), *args], text=True, encoding="utf-8", capture_output=True, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8'})
    assert before == {p: p.read_bytes() for p in files}
    return result


def test_boundary_sign_offset_and_full_output(tmp_path):
    r = run_audit(tmp_path, [row()], [(GRID-60000, GRID-1, 110.0), (GRID, GRID+59999, 999.0)], unrelated=True)
    assert (r.returncode, r.stderr) == (0, '')
    assert json.loads(r.stdout) == {
        'funding_json': str(tmp_path / 'funding.json'), 'klines_dir': str(tmp_path / 'klines'),
        'coverage': {'scope': 'observed', 'start_ms': GRID, 'end_ms': GRID, 'status': 'complete', 'expected_windows': 1, 'missing_funding_windows': [], 'funding_records': 1, 'matched': 1, 'missing_mark': 0, 'missing_kline': 0},
        'summary': {'mean_absolute_price_difference': 10.0, 'max_absolute_price_difference': 10.0, 'mean_long_error_per_btc': -0.01, 'mean_absolute_error_per_btc': 0.01},
        'settlements': [{'raw_funding_time_ms': GRID+8, 'boundary_ms': GRID, 'timestamp_offset_ms': 8, 'symbol': 'BTCUSDT', 'funding_rate': 0.001, 'mark_price': 100.0, 'proxy_close': 110.0, 'kline_close_time_ms': GRID-1, 'kline_file': str(tmp_path / 'klines' / '1970-01-01.parquet'), 'price_difference': 10.0, 'long_error_per_btc': -0.01, 'short_error_per_btc': 0.01}]}


def test_explicit_missing_windows_and_empty_input(tmp_path):
    r = run_audit(tmp_path, [], args=['--from', '1970-01-01', '--to', '1970-01-01'])
    assert (r.returncode, r.stderr) == (0, '')
    c = json.loads(r.stdout)['coverage']
    assert c == {'scope': 'requested', 'start_ms': 0, 'end_ms': 2*GRID, 'status': 'no-data', 'expected_windows': 3, 'missing_funding_windows': [0, GRID, 2*GRID], 'funding_records': 0, 'matched': 0, 'missing_mark': 0, 'missing_kline': 0}


def test_missing_mark_minute_and_middle_window(tmp_path):
    r = run_audit(tmp_path, [row(markPrice=None), row(fundingTime=3*GRID, markPrice='100')])
    assert (r.returncode, r.stderr) == (0, '')
    d = json.loads(r.stdout)
    assert d['coverage']['status'] == 'partial'
    assert d['coverage']['missing_funding_windows'] == [2*GRID]
    assert d['coverage']['missing_mark'] == 1
    assert d['coverage']['missing_kline'] == 2
    assert all(x['long_error_per_btc'] is None for x in d['settlements'])


@pytest.mark.parametrize('offset,rate,long_error', [(-5000, '-0.001', 0.01), (5000, '0', 0.0)])
def test_tolerance_endpoints_and_rates(tmp_path, offset, rate, long_error):
    r = run_audit(tmp_path, [row(fundingTime=GRID+offset, fundingRate=rate)], [(GRID-60000, GRID-1, 110.0)])
    assert (r.returncode, r.stderr) == (0, '')
    x = json.loads(r.stdout)['settlements'][0]
    assert (x['timestamp_offset_ms'], x['long_error_per_btc'], x['short_error_per_btc']) == (offset, long_error, -long_error)


def test_identical_duplicates_merge(tmp_path):
    r = run_audit(tmp_path, [row(), row()])
    assert (r.returncode, r.stderr) == (0, '')
    assert len(json.loads(r.stdout)['settlements']) == 1


@pytest.mark.parametrize('rows,klines,message', [
    ([row(fundingTime=GRID+5001)], [], "funding timestamp outside grid tolerance: {'raw_funding_time_ms': 28805001, 'rate': 0.001, 'snap_target_ms': 28800000, 'distance_ms': 5001}"),
    ([row(fundingTime=GRID-5001)], [], "funding timestamp outside grid tolerance: {'raw_funding_time_ms': 28794999, 'rate': 0.001, 'snap_target_ms': 28800000, 'distance_ms': 5001}"),
    ([row(fundingRate='NaN')], [], 'fundingRate must be finite'),
    ([row(fundingRate='oops')], [], 'fundingRate must be numeric'),
    ([row(markPrice='0')], [], 'markPrice must be finite and positive'),
    ([row(markPrice='Infinity')], [], 'markPrice must be finite and positive'),
    ([row(), row(markPrice='101')], [], f'conflicting funding records at {GRID+8}'),
    ([row(), row(fundingRate='0.002')], [], f'conflicting funding records at {GRID+8}'),
    ([row(), row(fundingTime=GRID+9)], [], f'two distinct raw rows snap to the same grid point {GRID}: existing raw_ms={GRID+8}, new raw_ms={GRID+9} (distance=9ms). This indicates a Binance schedule change or corrupt data — investigate before re-running.'),
    ([row()], [(GRID-60000, GRID-1, 100.0), (GRID-60000, GRID-1, 101.0)], f'duplicate kline close_time {GRID-1}'),
    ([row()], [(GRID-60000, GRID-1, float('inf'))], 'kline close must be finite and positive'),
])
def test_rejection_exact(tmp_path, rows, klines, message):
    r = run_audit(tmp_path, rows, klines)
    assert (r.returncode, r.stdout, r.stderr) == (2, '', f'error: {message}\n')


def test_invalid_boundary_exact(tmp_path):
    r = run_audit(tmp_path, [row()], [(GRID-60000, GRID-2, 100.0)])
    assert (r.returncode, r.stdout, r.stderr) == (2, '', f'error: invalid kline boundary in {tmp_path / "klines" / "1970-01-01.parquet"}\n')
