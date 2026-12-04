"""Synthetic input fixture only: no CLI, Replay, edge or profitability claim."""
import hashlib
import json
from datetime import datetime, timezone
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq
import pytest


BASE_MS = 1_785_542_400_000  # 2026-08-01T00:00:00Z
STRATEGY = 'backend_nautilus/tests/fixtures/strategies/parity_test.yaml'


def logical_digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def make_fixture(root):
    # Schemas mirror test_cache_dead_day_gate and test_klines_aggregation.
    trades = [{'timestamp': BASE_MS + i * 60_000 + offset, 'price': 50_000.0,
               'quantity': 1.0, 'is_buyer_maker': maker}
              for i in range(10) for offset, maker in ((1_000, False), (31_000, True))]
    klines = [{'open_time': BASE_MS + i * 60_000, 'open': 50_000.0,
               'high': 50_000.0, 'low': 50_000.0, 'close': 50_000.0,
               'volume': 2.0, 'taker_buy_volume': 1.0} for i in range(10)]
    manifest = {'strategy': STRATEGY,
                'utc_range': {'start': '2026-08-01T00:00:00Z', 'end_exclusive': '2026-08-01T00:10:00Z'},
                'decision_bars_ms': [BASE_MS + 300_000, BASE_MS + 600_000], 'files': {}}
    for name, rows in (('aggTrades', trades), ('klines_1m', klines)):
        relative = f'btcusdt/{name}/2026-08-01.parquet'
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pylist(rows), path)
        manifest['files'][name] = {'path': relative, 'row_count': len(rows), 'rows': rows,
                                   'logical_sha256': logical_digest(rows),
                                   'parquet_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    (root / 'manifest.json').write_text(json.dumps(manifest, sort_keys=True, indent=2), encoding='utf-8')
    return manifest


@pytest.fixture
def fixture_root(tmp_path):
    with TemporaryDirectory(dir=tmp_path) as directory:
        from pathlib import Path
        yield Path(directory)


def test_fixture_round_trip_is_exact_and_deterministic(fixture_root, request):
    tmp_path = fixture_root
    first = make_fixture(tmp_path / 'first')
    second = make_fixture(tmp_path / 'second')
    assert first == second
    assert first['strategy'] == STRATEGY
    assert first['utc_range'] == {'start': '2026-08-01T00:00:00Z', 'end_exclusive': '2026-08-01T00:10:00Z'}
    assert first['decision_bars_ms'] == [BASE_MS + 300_000, BASE_MS + 600_000]
    for name, count in [('aggTrades', 20), ('klines_1m', 10)]:
        expected = first['files'][name]
        assert expected['row_count'] == count
        for root in (tmp_path / 'first', tmp_path / 'second'):
            assert json.loads((root / 'manifest.json').read_text(encoding='utf-8')) == first
            assert hashlib.sha256((root / expected['path']).read_bytes()).hexdigest() == expected['parquet_sha256']
            rows = pq.read_table(root / expected['path']).to_pylist()
            assert rows == expected['rows']
            assert logical_digest(rows) == expected['logical_sha256']
        assert len(expected['rows']) == count
    trades = first['files']['aggTrades']['rows']
    klines = first['files']['klines_1m']['rows']
    assert [r['timestamp'] for r in trades] == [BASE_MS + i * 60_000 + j for i in range(10) for j in (1_000, 31_000)]
    assert [r['open_time'] for r in klines] == [BASE_MS + i * 60_000 for i in range(10)]
    assert all(r['price'] == 50_000.0 and r['quantity'] == 1.0 for r in trades)
    assert all((r['open'], r['high'], r['low'], r['close'], r['volume'], r['taker_buy_volume']) == (50_000.0, 50_000.0, 50_000.0, 50_000.0, 2.0, 1.0) for r in klines)
    assert [r['is_buyer_maker'] for r in trades] == [False, True] * 10
    assert datetime.fromtimestamp(BASE_MS / 1000, timezone.utc).isoformat() == '2026-08-01T00:00:00+00:00'
    request.config.pluginmanager.get_plugin('terminalreporter').write_line('SYNTHETIC_FIXTURE ' + json.dumps({k: v for k, v in first.items() if k != 'files'} | {'files': {k: {x: y for x, y in v.items() if x != 'rows'} for k, v in first['files'].items()}}, sort_keys=True))
