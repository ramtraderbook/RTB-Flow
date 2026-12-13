"""Independent CLI-to-disk checks using synthetic local Nautilus replay data."""
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
DAYS = ['2026-08-01', '2026-08-02', '2026-08-03']
STRATEGY = '05152026_diagnostic_vwap_tap_fidelity'


def _source(data, day, timestamps=None):
    path = data / 'btcusdt' / 'aggTrades' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    timestamps = timestamps or [int(pd.Timestamp(day, tz='UTC').value // 1_000_000) + 1000]
    pd.DataFrame({'timestamp': timestamps, 'price': [95000.] * len(timestamps),
                  'quantity': [.001] * len(timestamps),
                  'is_buyer_maker': [False] * len(timestamps)}).to_parquet(path, index=False)


def _run(script, *args):
    return subprocess.run([sys.executable, '-B', str(ROOT / 'scripts' / script), *map(str, args)],
                          cwd=ROOT, capture_output=True, text=True, timeout=90)


def _replay(data, output, *extra):
    return _run('run_backtest_nautilus.py', '--strategy', STRATEGY,
                '--from', DAYS[0], '--to', DAYS[2], '--data-dir', data,
                '--output', output, '--no-funding-settlement', *extra)


def _metrics(output):
    return json.loads((output / 'metrics.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('catalog', [False, True])
def test_actual_replay_gap_records_only_consumed_utc_days(tmp_path, catalog):
    data, output, cat = tmp_path / 'data', tmp_path / 'output', tmp_path / 'catalog'
    for day in (DAYS[0], DAYS[2]):
        _source(data, day)
    # A previous day is a possible warmup/carry source, never replay evidence.
    _source(data, '2026-07-31')
    if catalog:
        # Catalog freshness requires a marker for every requested date; an empty
        # source creates a valid marker without introducing any trade ticks.
        _source(data, DAYS[1])
        empty = data / 'btcusdt' / 'aggTrades' / f'{DAYS[1]}.parquet'
        pd.read_parquet(empty).iloc[:0].to_parquet(empty, index=False)
        converted = _run('convert_aggTrades_to_catalog.py', '--from', DAYS[0], '--to', DAYS[2],
                         '--data-dir', data, '--catalog-dir', cat)
        assert converted.returncode == 0, (converted.stdout, converted.stderr)
    proc = _replay(data, output, *(['--use-catalog', '--catalog-dir', cat] if catalog else []))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert _metrics(output)['processed_aggtrade_days_utc'] == [DAYS[0], DAYS[2]]


@pytest.mark.parametrize('catalog', [False, True])
@pytest.mark.parametrize('limit', [1, 2, 3])
def test_truncated_replay_must_not_claim_full_day_coverage(tmp_path, catalog, limit):
    data, output, cat = tmp_path / 'data', tmp_path / 'output', tmp_path / 'catalog'
    for day in DAYS:
        start = int(pd.Timestamp(day, tz='UTC').value // 1_000_000)
        _source(data, day, [start + 1000, start + 2000])
    if catalog:
        converted = _run('convert_aggTrades_to_catalog.py', '--from', DAYS[0], '--to', DAYS[2],
                         '--data-dir', data, '--catalog-dir', cat)
        assert converted.returncode == 0, (converted.stdout, converted.stderr)
    proc = _replay(data, output, '--max-ticks', str(limit),
                   *(['--use-catalog', '--catalog-dir', cat] if catalog else []))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    metrics = _metrics(output)
    assert metrics['processed_aggtrade_days_utc'] == []
    assert metrics['result_class'] != 'VALIDATED'


def test_complete_replay_records_all_days(tmp_path):
    data, output = tmp_path / 'data', tmp_path / 'output'
    for day in DAYS:
        _source(data, day)
    proc = _replay(data, output)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert _metrics(output)['processed_aggtrade_days_utc'] == DAYS


def test_failed_replay_does_not_write_full_coverage(tmp_path):
    data, output = tmp_path / 'data', tmp_path / 'output'
    _source(data, DAYS[0])
    # A present but invalid parquet triggers an actual later-day replay failure.
    path = data / 'btcusdt' / 'aggTrades' / f'{DAYS[2]}.parquet'
    path.write_bytes(b'not parquet')
    proc = _replay(data, output)
    assert proc.returncode != 0, (proc.stdout, proc.stderr)
    assert not (output / 'metrics.json').exists()
