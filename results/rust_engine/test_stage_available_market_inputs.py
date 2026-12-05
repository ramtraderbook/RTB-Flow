import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pandas as pd
import pytest

from results.rust_engine.stage_available_market_inputs import DAYS, KLINES, METRICS, stage_metrics, stage_klines


def zipped(name, frame):
    b = io.BytesIO()
    with zipfile.ZipFile(b, 'w') as z:
        z.writestr(name, frame.to_csv(index=False))
    return b.getvalue()


def metrics(day, duplicate=False):
    times = pd.date_range(day, periods=288, freq='5min').strftime('%Y-%m-%d %H:%M:%S').tolist()
    if duplicate:
        times[-1] = times[0]
    times = times[6:] + times[:6]
    frame = pd.DataFrame({'create_time': times, 'symbol': 'BTCUSDT', 'sum_open_interest': 5.0,
                          **{k: 1 for k in METRICS[3:]}})
    return zipped(f'BTCUSDT-metrics-{day}.csv', frame)


def klines(day, bad=False):
    start = int(pd.Timestamp(day, tz='UTC').timestamp() * 1000)
    rows = [[start+i*60000, 10, 11, 9, 10, 4, start+i*60000+59999, 40, 2, 1, 10, 0] for i in range(1440)]
    if bad:
        rows[-1][0] = rows[0][0]
    return zipped(f'BTCUSDT-1m-{day}.csv', pd.DataFrame(rows, columns=KLINES))


def test_shuffled_metrics_and_duplicate(tmp_path):
    stage_metrics('2026-10-01', metrics('2026-10-01'), tmp_path)
    out = pd.read_parquet(tmp_path / 'btcusdt/oi_history/2026-10-01.parquet')
    assert len(out) == 288 and out.timestamp.is_monotonic_increasing
    with pytest.raises(ValueError):
        stage_metrics('2026-10-01', metrics('2026-10-01', True), tmp_path / 'other')
    assert not (tmp_path / 'other/btcusdt/oi_history/2026-10-01.parquet').exists()


def test_kline_schema_and_grid(tmp_path):
    stage_klines('2026-10-01', klines('2026-10-01'), tmp_path)
    frame = pd.read_parquet(tmp_path / 'btcusdt/klines_1m/2026-10-01.parquet')
    assert len(frame) == 1440 and 'trades' in frame and 'count' not in frame and 'ignore' not in frame
    with pytest.raises(ValueError):
        stage_klines('2026-10-01', klines('2026-10-01', True), tmp_path / 'other')


def inventory(source):
    entries = []
    for i, day in enumerate(DAYS):
        stamp = int(pd.Timestamp(day, tz='UTC').timestamp() * 1000)
        agg = pd.DataFrame([[100+i*2, 10., 1., 200+i*2, 200+i*2, stamp, True],
                            [101+i*2, 11., 2., 201+i*2, 201+i*2, stamp+1, False]],
                           columns=['agg_trade_id', 'price', 'quantity', 'first_trade_id', 'last_trade_id', 'transact_time', 'is_buyer_maker'])
        for family, stem, content in [('aggTrades', 'aggTrades', zipped(f'BTCUSDT-aggTrades-{day}.csv', agg)),
                                      ('metrics', 'metrics', metrics(day)), ('klines_1m', '1m', klines(day))]:
            name = f'BTCUSDT-{stem}-{day}.zip'
            (source / name).write_bytes(content)
            entries.append({'date': day, 'type': family, 'file': name, 'sha256': hashlib.sha256(content).hexdigest(),
                            'archive_bytes': len(content), 'archive_verified': True, 'status': 200})
    receipt = {'inventory_sha256': 'a'*64, 'objects': entries, 'total_bytes': sum(e['archive_bytes'] for e in entries),
               'canonical_parquet_prepared': False, 'replay_executed': False}
    data = json.dumps(receipt).encode()
    (source / 'verified-download-receipt.json').write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def cli(source, root, sha):
    script = Path(__file__).with_name('stage_available_market_inputs.py')
    return subprocess.run([sys.executable, '-B', str(script), '--source-dir', str(source), '--data-dir', str(root), '--receipt-sha256', sha], capture_output=True, text=True)


def test_cli_batch_and_tamper(tmp_path):
    source = tmp_path / 'source'; source.mkdir()
    sha = inventory(source)
    output = tmp_path / 'output'; output.mkdir()
    result = cli(source, output, sha)
    assert result.returncode == 0, result.stderr
    assert 'ready manifest sha256=' in result.stdout and result.stderr == ''
    manifest = json.loads((output / 'staging-manifest.json').read_text())
    assert len(manifest['files']) == 24 and len(manifest['agg_boundaries']) == 7
    assert all(x['contiguous'] for x in manifest['agg_boundaries'])
    for entry in manifest['files']:
        assert hashlib.sha256((output / entry['path']).read_bytes()).hexdigest() == entry['sha256']
    reject = tmp_path / 'reject'; reject.mkdir()
    result = cli(source, reject, '0'*64)
    assert result.returncode == 1 and 'receipt checksum mismatch' in result.stderr and result.stdout == ''
    assert not (reject / 'staging-manifest.json').exists()
    archive = source / f'BTCUSDT-aggTrades-{DAYS[0]}.zip'
    archive.write_bytes(archive.read_bytes() + b'x')
    result = cli(source, reject, sha)
    assert result.returncode == 1 and 'archive checksum/size mismatch' in result.stderr
    assert not (reject / 'staging-manifest.json').exists()
