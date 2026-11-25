import os
import json
import hashlib
import pytest
import pyarrow as pa
import pyarrow.parquet as pq
from backend_nautilus.data.source_manifest import build_source_manifest, build_dataset_manifest, verify_manifest, classify_legacy_cache_artifact


def test_changed_bytes_same_metadata(tmp_path):
    p = tmp_path / 'aggTrades' / '2026-02-02.parquet'
    p.parent.mkdir()
    def write(value):
        pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [value]}), p, compression='NONE')
    write(1)
    m = build_source_manifest(p, feed='aggTrades', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    st = p.stat()
    write(2)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert p.stat().st_size == st.st_size
    assert verify_manifest(m, tmp_path)['status'] == 'SOURCE_CHANGED'


def test_manifest_tamper_and_escape(tmp_path):
    m = build_dataset_manifest([{'manifest_schema': 'rtb-source-manifest/v1', 'path': '../outside', 'completeness': 'closed_utc_day_verified', 'source_file_sha256': 'x'}])
    assert verify_manifest(m, tmp_path)['status'] == 'SOURCE_INCOMPLETE'
    m['entries'][0]['path'] = 'changed'
    assert verify_manifest(m, tmp_path)['status'] == 'SOURCE_INCOMPLETE'
    assert verify_manifest(m, tmp_path)['reasons']


def test_funding_json(tmp_path):
    p = tmp_path / 'funding_rates.json'
    p.write_text(json.dumps({'rows': [[1770000000000, 0.01]]}))
    m = build_source_manifest(p, feed='funding_rate', symbol='BTCUSDT', utc_day=None, data_root=tmp_path)
    assert m['utc_day'] is None
    assert m['completeness'] == 'partial'  # no expected range supplied
    assert not m['rows_outside_utc_day']
    assert m['row_count'] == 1
    assert m['min_event_ts'] == 1770000000000


def test_aux_changed_and_missing_and_short(tmp_path):
    day = '2026-02-02'
    agg = tmp_path / 'agg.parquet'
    aux = tmp_path / 'oi.parquet'
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1]}), agg)
    pq.write_table(pa.table({'timestamp': [1770000000000], 'value': [1]}), aux)
    a = build_source_manifest(agg, feed='aggTrades', symbol='BTCUSDT', utc_day=day, data_root=tmp_path)
    b = build_source_manifest(aux, feed='oi_history', symbol='BTCUSDT', utc_day=day, data_root=tmp_path)
    assert b['completeness'] == 'partial'
    pq.write_table(pa.table({'timestamp': [1770000000000], 'value': [2]}), aux)
    result = verify_manifest(build_dataset_manifest([a, b]), tmp_path)
    assert result['status'] == 'SOURCE_CHANGED'
    assert any('oi.parquet' in reason for reason in result['reasons'])
    missing = build_source_manifest(tmp_path / 'missing', feed='oi_history', symbol='BTCUSDT', utc_day=day, data_root=tmp_path)
    assert verify_manifest(missing, tmp_path)['status'] == 'SOURCE_INCOMPLETE'
    pq.write_table(pa.table({'timestamp': [1770000000]}), aux)
    assert build_source_manifest(aux, feed='oi_history', symbol='BTCUSDT', utc_day=day, data_root=tmp_path)['timestamp_unit_suspect']


def test_explicit_expected_empty(tmp_path):
    p = tmp_path / 'empty.parquet'
    pq.write_table(pa.table({'timestamp': pa.array([], type=pa.int64())}), p)
    m = build_source_manifest(p, feed='liquidations', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path, expected_empty=True)
    assert m['completeness'] == 'expected_empty'
    assert verify_manifest(m, tmp_path)['status'] == 'CERTIFIED_SOURCE'
    assert build_source_manifest(p, feed='liquidations', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)['completeness'] == 'partial'


def test_cli(tmp_path):
    from scripts.source_manifest_cli import main
    data = tmp_path / 'data'
    p = data / 'btcusdt' / 'aggTrades' / '2026-02-02.parquet'
    p.parent.mkdir(parents=True)
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1]}), p)
    out = tmp_path / 'manifest.json'
    args = ['inspect', '--data-dir', str(data), '--symbol', 'BTCUSDT', '--feed', 'aggTrades', '--from', '2026-02-02', '--to', '2026-02-02', '--out']
    assert main(args + [str(data / 'bad.json')]) == 2
    assert main(args + [str(out)]) == 0
    assert main(['verify', '--manifest', str(out), '--data-dir', str(data)]) == 0
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [2]}), p)
    assert main(['verify', '--manifest', str(out), '--data-dir', str(data)]) == 1
    assert main(['verify']) == 2


def test_invalid_manifests_fail_closed(tmp_path):
    from scripts.source_manifest_cli import main
    assert verify_manifest({}, tmp_path)['status'] == 'SOURCE_INCOMPLETE'
    assert verify_manifest({'entries': []}, tmp_path)['status'] == 'SOURCE_INCOMPLETE'
    invalid = tmp_path / 'bad.json'
    invalid.write_text('not json')
    assert main(['verify', '--manifest', str(invalid), '--data-dir', str(tmp_path)]) == 1
    invalid.write_text(json.dumps({'manifest_schema': 'wrong'}))
    assert main(['verify', '--manifest', str(invalid), '--data-dir', str(tmp_path)]) == 1
    assert main(['verify', '--manifest', str(tmp_path / 'absent'), '--data-dir', str(tmp_path)]) == 2


def test_producer_is_not_inferred(tmp_path):
    p = tmp_path / 'x.parquet'
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1]}), p)
    m = build_source_manifest(p, feed='aggTrades', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    assert m['ingestion_producer_revision'] is None
    assert m['inspected_by_revision']
    assert any('ingestion_producer_revision' in x for x in m['limitations'])
    m['row_count'] += 1
    assert verify_manifest(m, tmp_path)['status'] == 'SOURCE_INCOMPLETE'


@pytest.mark.parametrize('field,value', [('source_file_sha256', 123), ('source_file_sha256', 'xyz'), ('size', True), ('size', -1), ('row_count', False), ('row_count', -1), ('path', 5), ('path', '../escape'), ('path', '/absolute'), ('path', 'SYMLINK_ESCAPE'), ('entries', {})])
def test_malformed_types_fail_closed(tmp_path, field, value):
    from scripts.source_manifest_cli import main
    p = tmp_path / 'source.parquet'
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1]}), p)
    m = build_source_manifest(p, feed='aggTrades', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    if field == 'entries':
        m = {'entries': value}
    else:
        if value == 'SYMLINK_ESCAPE':
            outside = tmp_path.parent / (tmp_path.name + '-outside')
            outside.mkdir()
            try:
                (tmp_path / 'link').symlink_to(outside, target_is_directory=True)
            except OSError:
                pytest.skip('symlink creation unavailable')
            value = 'link/file.parquet'
        m[field] = value
        m['self_hash'] = hashlib.sha256(json.dumps({k: v for k, v in m.items() if k != 'self_hash'}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    result = verify_manifest(m, tmp_path)
    assert result['status'] == 'SOURCE_INCOMPLETE'
    assert result['reasons']
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps(m))
    assert main(['verify', '--manifest', str(manifest), '--data-dir', str(tmp_path)]) == 1


def test_dataset_order_and_legacy(tmp_path):
    a, b = {'x': 1}, {'x': 2}
    assert build_dataset_manifest([a, b]) == build_dataset_manifest([b, a])
    assert build_dataset_manifest([a]) != build_dataset_manifest([b])
    assert classify_legacy_cache_artifact(tmp_path / 'old.pkl.gz') == 'LEGACY_UNCERTIFIED'
