import os
import json
import hashlib
import pytest
import pyarrow as pa
import pyarrow.parquet as pq
from backend_nautilus.data.source_manifest import build_source_manifest, build_dataset_manifest, verify_manifest, classify_legacy_cache_artifact


def test_legacy_source_manifest_sidecar_writer_keeps_public_behavior(tmp_path):
    from backend_nautilus.data.source_manifest import write_sidecar

    cache_file = tmp_path / "existing.pkl.gz"
    cache_file.write_bytes(b"untouched cache")
    sidecar = write_sidecar(cache_file, {"entries": [], "root": "example"})

    assert sidecar == tmp_path / "existing.pkl.gz.source.json"
    assert sidecar.read_bytes() == b'{"entries":[],"root":"example"}'
    assert classify_legacy_cache_artifact(cache_file) == "SIDECAR_PRESENT"
    assert cache_file.read_bytes() == b"untouched cache"


@pytest.mark.parametrize('field,value', [('completeness', 'closed_utc_day_verified'), ('row_count', 42), ('completeness', 'expected_empty')])
def test_self_rehashed_content_forgery_is_changed(tmp_path, field, value):
    p = tmp_path / 'source.parquet'
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1]}), p)
    m = build_source_manifest(p, feed='aggTrades', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    m[field] = value
    m['self_hash'] = hashlib.sha256(json.dumps({k: v for k, v in m.items() if k != 'self_hash'}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    result = verify_manifest(m, tmp_path)
    assert result['status'] == 'SOURCE_CHANGED'
    assert any(field in reason for reason in result['reasons'])


@pytest.mark.parametrize('legacy', [False, True])
def test_open_day_then_closed_requires_reinspection(tmp_path, legacy):
    import datetime as dt
    p = tmp_path / 'source.parquet'
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1], 'price': [1.0], 'quantity': [1.0], 'is_buyer_maker': [True]}), p)
    m = build_source_manifest(p, feed='aggTrades', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path, now=dt.datetime(2026, 2, 2, tzinfo=dt.timezone.utc))
    if legacy:
        m['limitations'].remove('day_open_at_inspection')
        m['self_hash'] = hashlib.sha256(json.dumps({k: v for k, v in m.items() if k != 'self_hash'}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    result = verify_manifest(m, tmp_path, now=dt.datetime(2026, 2, 4, tzinfo=dt.timezone.utc))
    assert result['status'] == 'SOURCE_INCOMPLETE'
    assert any('re-inspect: day closed after inspection' in x for x in result['reasons'])


@pytest.mark.parametrize('days,feeds', [(['2026-02-02', '2026-02-04'], ['aggTrades']), (['2026-02-02'], ['aggTrades', 'aggTrades'])])
def test_inventory_integrity_days_and_feeds(tmp_path, days, feeds):
    p = tmp_path / 'source.parquet'
    pq.write_table(pa.table({'timestamp': [1770000000000]}), p)
    m = build_source_manifest(p, feed='aggTrades', symbol='BTCUSDT', utc_day=days[0], data_root=tmp_path)
    result = verify_manifest(build_dataset_manifest([m], {'symbol': 'BTCUSDT', 'feeds': feeds, 'days': days}), tmp_path)
    assert result['status'] == 'SOURCE_INCOMPLETE'
    assert ('invalid days' if len(days) > 1 else 'duplicate feeds') in ' '.join(result['reasons'])


@pytest.mark.parametrize('feed,column,n', [( 'klines_1m', c, 1440) for c in ('open', 'high', 'low', 'close', 'volume')] + [('oi_history', 'sum_open_interest', 288)] + [('net_positions', c, 288) for c in ('longAccount', 'shortAccount')])
def test_all_null_required_values_are_unusable(tmp_path, feed, column, n):
    from backend_nautilus.data.source_manifest import REQUIRED_COLUMNS
    start = 1769990400000
    cols = {name: [1.0] * n for name in REQUIRED_COLUMNS[feed]}
    cols['open_time' if feed == 'klines_1m' else 'timestamp'] = [start + i * (86400000 // n) for i in range(n)]
    cols[column] = pa.array([None] * n, type=pa.float64())
    p = tmp_path / 'data.parquet'
    pq.write_table(pa.table(cols), p)
    m = build_source_manifest(p, feed=feed, symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    assert m['completeness'] == 'partial' and 'schema_unusable' in m['limitations']


@pytest.mark.parametrize('exists', [True, False])
def test_cli_invalid_manifest_json_status(tmp_path, capsys, exists):
    from scripts.source_manifest_cli import main
    p = tmp_path / 'manifest.json'
    if exists:
        p.write_text('{')
    assert main(['verify', '--manifest', str(p), '--data-dir', str(tmp_path)]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)['status'] == 'INVALID_MANIFEST'
    assert captured.err == ''


@pytest.mark.parametrize('case', ['cap', 'grid', 'order', 'duplicate', 'symbol', 'type', 'empty'])
def test_funding_loader_checks(tmp_path, case):
    base = 1769990400000
    rows = [[base + i * 28800000, 0.001] for i in range(3)]
    symbol = 'BTCUSDT'
    if case == 'cap': rows[1][1] = 0.01
    if case == 'grid': rows[1][0] += 1
    if case == 'order': rows.reverse()
    if case == 'duplicate': rows[1][0] = rows[0][0]
    if case == 'symbol': symbol = 'ETHUSDT'
    if case == 'type': rows[1][1] = None
    if case == 'empty': rows = []
    p = tmp_path / 'funding.json'
    p.write_text(json.dumps({'symbol': symbol, 'rows': rows}))
    result = build_source_manifest(p, feed='funding_rate', symbol='BTCUSDT', utc_day=None, data_root=tmp_path, requested_range=('2026-02-02', '2026-02-02'))
    assert result['completeness'] == 'partial'


def test_dataset_inventory_rejects_missing_and_duplicate(tmp_path):
    p = tmp_path / 'source.parquet'
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1]}), p)
    m = build_source_manifest(p, feed='aggTrades', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    inventory = {'symbol': 'BTCUSDT', 'feeds': ['aggTrades'], 'days': ['2026-02-02', '2026-02-03']}
    assert verify_manifest(build_dataset_manifest([m], inventory), tmp_path)['status'] == 'SOURCE_INCOMPLETE'
    inventory['days'] = ['2026-02-02']
    result = verify_manifest(build_dataset_manifest([m, m], inventory), tmp_path)
    assert result['status'] == 'SOURCE_INCOMPLETE'
    assert any('duplicate' in r for r in result['reasons'])


def test_logical_symlink_repoint_is_changed(tmp_path):
    first, second, link = (tmp_path / name for name in ('first.parquet', 'second.parquet', 'logical.parquet'))
    for p, value in ((first, 1), (second, 2)):
        pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [value]}), p)
    try:
        link.symlink_to(first)
    except OSError:
        pytest.skip('symlink creation unavailable')
    m = build_source_manifest(link, feed='aggTrades', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    assert m['path'] == 'logical.parquet'
    link.unlink()
    link.symlink_to(second)
    assert verify_manifest(m, tmp_path)['status'] == 'SOURCE_CHANGED'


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


@pytest.mark.parametrize('missing_feed', ['aggTrades', 'klines_1m', 'oi_history', 'liquidations', 'net_positions', 'funding_rate'])
def test_cache_build_six_feeds(tmp_path, missing_feed):
    from scripts.source_manifest_cli import main
    import datetime as dt
    root = tmp_path / 'data'
    days = ['2026-02-02', '2026-02-03']
    feeds = ['aggTrades', 'klines_1m', 'oi_history', 'liquidations', 'net_positions', 'funding_rate']
    for feed in feeds:
        folder = root / 'btcusdt' / feed
        folder.mkdir(parents=True)
        if feed == 'funding_rate':
            (folder / 'funding_rates.json').write_text(json.dumps({'symbol': 'BTCUSDT', 'rows': [[1769990400000 + i * 28800000, 0.001] for i in range(6)]}))
            continue
        for day in days:
            start = int(dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
            n = 1440 if feed == 'klines_1m' else 288 if feed in ('oi_history', 'net_positions') else 1
            times = [start + i * (86400000 // n) for i in range(n)]
            cols = {'timestamp': times}
            if feed == 'aggTrades': cols.update(agg_trade_id=[1], price=[1.0], quantity=[1.0], is_buyer_maker=[True])
            if feed == 'liquidations': cols.update(price=[1.0], quantity=[1.0], side=['BUY'])
            if feed == 'oi_history': cols['sum_open_interest'] = [1.0] * n
            if feed == 'net_positions': cols.update(longAccount=[1.0] * n, shortAccount=[1.0] * n)
            if feed == 'klines_1m': cols = {'open_time': times, **{k: [1.0] * n for k in ('open', 'high', 'low', 'close', 'volume')}}
            pq.write_table(pa.table(cols), folder / (day + '.parquet'))
    out = tmp_path / 'manifest.json'
    args = ['inspect', '--data-dir', str(root), '--symbol', 'BTCUSDT', '--profile', 'cache_build', '--from', days[0], '--to', days[-1], '--out', str(out)]
    assert main(args) == 0
    manifest = json.loads(out.read_text())
    assert verify_manifest(manifest, root, profile='cache_build')['status'] == 'CERTIFIED_SOURCE_UNVERIFIED_COVERAGE'
    assert main(['verify', '--data-dir', str(root), '--manifest', str(out), '--profile', 'cache_build']) == 0
    entries = [e for e in manifest['entries'] if e['feed'] != missing_feed]
    inventory = dict(manifest['inventory'], feeds=[f for f in feeds if f != missing_feed])
    reduced = build_dataset_manifest(entries, inventory)
    result = verify_manifest(reduced, root, profile='cache_build')
    assert result['status'] == 'SOURCE_INCOMPLETE'
    assert missing_feed in ' '.join(result['reasons'])
    omitted_path = root / 'btcusdt' / missing_feed / ('funding_rates.json' if missing_feed == 'funding_rate' else days[0] + '.parquet')
    original_bytes = omitted_path.read_bytes()
    omitted_path.write_bytes(original_bytes + b'changed')
    assert verify_manifest(reduced, root)['status'] == 'CERTIFIED_INVENTORY_ONLY'
    omitted_path.write_bytes(original_bytes)
    (root / 'btcusdt' / 'funding_rate' / 'funding_rates.json').write_text(json.dumps({'rows': [[1769990400000, 0.01]]}))
    assert main(args) == 1
    assert verify_manifest(json.loads(out.read_text()), root, profile='cache_build')['status'] == 'SOURCE_INCOMPLETE'


@pytest.mark.parametrize('days', [['bad-date'], ['2026-02-03', '2026-02-02'], ['2026-02-02', '2026-02-02']])
def test_invalid_inventory_days_fail_integrity(tmp_path, days):
    p = tmp_path / 'source.parquet'
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1]}), p)
    entry = build_source_manifest(p, feed='aggTrades', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    result = verify_manifest(build_dataset_manifest([entry], {'symbol': 'BTCUSDT', 'feeds': ['aggTrades'], 'days': days}), tmp_path)
    assert result['status'] == 'SOURCE_INCOMPLETE'
    assert 'integrity' in ' '.join(result['reasons'])


def test_funding_requested_range(tmp_path):
    p = tmp_path / 'btcusdt' / 'funding_rate' / 'funding_rates.json'
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({'symbol': 'BTCUSDT', 'rows': [[1769990400000 + i * 28800000, 0.001] for i in range(6)]}))
    kwargs = dict(feed='funding_rate', symbol='BTCUSDT', utc_day=None, data_root=tmp_path, requested_range=('2026-02-02', '2026-02-03'))
    entry = build_source_manifest(p, **kwargs)
    assert entry['completeness'] == 'closed_utc_day_verified'
    assert verify_manifest(build_dataset_manifest([entry], {'symbol': 'BTCUSDT', 'feeds': ['funding_rate'], 'days': ['2026-02-02', '2026-02-03']}), tmp_path)['status'] == 'CERTIFIED_INVENTORY_ONLY'
    mismatch = verify_manifest(build_dataset_manifest([entry], {'symbol': 'BTCUSDT', 'feeds': ['funding_rate'], 'days': ['2026-02-02']}), tmp_path)
    assert mismatch['status'] == 'SOURCE_INCOMPLETE'
    assert 'integrity' in ' '.join(mismatch['reasons'])
    p.write_text(json.dumps({'rows': [[1769990400000, 0.01]]}))
    assert build_source_manifest(p, **kwargs)['completeness'] == 'partial'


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
    agg = tmp_path / 'btcusdt' / 'aggTrades' / (day + '.parquet')
    aux = tmp_path / 'btcusdt' / 'oi_history' / (day + '.parquet')
    agg.parent.mkdir(parents=True)
    aux.parent.mkdir(parents=True)
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1]}), agg)
    pq.write_table(pa.table({'timestamp': [1770000000000], 'value': [1]}), aux)
    a = build_source_manifest(agg, feed='aggTrades', symbol='BTCUSDT', utc_day=day, data_root=tmp_path)
    b = build_source_manifest(aux, feed='oi_history', symbol='BTCUSDT', utc_day=day, data_root=tmp_path)
    assert b['completeness'] == 'partial'
    pq.write_table(pa.table({'timestamp': [1770000000000], 'value': [2]}), aux)
    result = verify_manifest(build_dataset_manifest([a, b], {'symbol': 'BTCUSDT', 'feeds': ['aggTrades', 'oi_history'], 'days': [day]}), tmp_path)
    assert result['status'] == 'SOURCE_CHANGED'
    assert any('oi_history' in reason for reason in result['reasons'])
    missing = build_source_manifest(tmp_path / 'missing', feed='oi_history', symbol='BTCUSDT', utc_day=day, data_root=tmp_path)
    assert verify_manifest(missing, tmp_path)['status'] == 'SOURCE_INCOMPLETE'
    pq.write_table(pa.table({'timestamp': [1770000000]}), aux)
    assert build_source_manifest(aux, feed='oi_history', symbol='BTCUSDT', utc_day=day, data_root=tmp_path)['timestamp_unit_suspect']


def test_explicit_expected_empty(tmp_path):
    p = tmp_path / 'empty.parquet'
    pq.write_table(pa.table({'timestamp': pa.array([], type=pa.int64()), 'price': pa.array([], type=pa.float64()), 'quantity': pa.array([], type=pa.float64()), 'side': pa.array([], type=pa.string())}), p)
    m = build_source_manifest(p, feed='liquidations', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path, expected_empty=True)
    assert m['completeness'] == 'expected_empty'
    assert verify_manifest(m, tmp_path)['status'] == 'CERTIFIED_INVENTORY_ONLY'
    assert build_source_manifest(p, feed='liquidations', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)['completeness'] == 'partial'


@pytest.mark.parametrize('feed', ['aggTrades', 'oi_history', 'net_positions', 'liquidations', 'klines_1m'])
def test_missing_time_schema_is_partial(tmp_path, feed):
    p = tmp_path / 'bad.parquet'
    pq.write_table(pa.table({'other': [1]}), p)
    m = build_source_manifest(p, feed=feed, symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    assert m['completeness'] == 'partial'
    assert 'schema_unusable' in m['limitations']


def test_kline_timestamp_only_schema_is_unusable(tmp_path):
    p = tmp_path / 'klines.parquet'
    start = 1769990400000  # 2026-02-02 UTC
    pq.write_table(pa.table({'open_time': [start + i * 60000 for i in range(1440)]}), p)
    m = build_source_manifest(p, feed='klines_1m', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    assert m['completeness'] == 'partial'
    assert 'schema_unusable' in m['limitations']


def test_duplicate_cadence_slots_are_partial(tmp_path):
    p = tmp_path / 'klines.parquet'
    pq.write_table(pa.table({'open_time': [1770000000000] * 1440}), p)
    m = build_source_manifest(p, feed='klines_1m', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    assert m['completeness'] == 'partial'
    assert 'cadence_slots_incomplete' in m['limitations']


def test_event_feed_never_certifies_coverage(tmp_path):
    import datetime as dt
    p = tmp_path / 'event.parquet'
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1], 'price': [1.0], 'quantity': [1.0], 'is_buyer_maker': [True]}), p)
    kwargs = dict(feed='aggTrades', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    past = build_source_manifest(p, **kwargs, now=dt.datetime(2026, 2, 4, tzinfo=dt.timezone.utc))
    assert past['completeness'] == 'closed_utc_day_unverified_coverage'
    current = build_source_manifest(p, **kwargs, now=dt.datetime(2026, 2, 2, 12, tzinfo=dt.timezone.utc))
    assert current['completeness'] == 'partial'


def test_cli_refuses_hardlinked_output(tmp_path):
    from scripts.source_manifest_cli import main
    data = tmp_path / 'data'
    p = data / 'btcusdt' / 'aggTrades' / '2026-02-02.parquet'
    p.parent.mkdir(parents=True)
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1]}), p)
    original = p.read_bytes()
    out = tmp_path / 'linked.json'
    os.link(p, out)
    args = ['inspect', '--data-dir', str(data), '--symbol', 'BTCUSDT', '--feed', 'aggTrades', '--from', '2026-02-02', '--to', '2026-02-02', '--out', str(out)]
    assert main(args) == 2
    assert p.read_bytes() == original


def test_cli(tmp_path):
    from scripts.source_manifest_cli import main
    data = tmp_path / 'data'
    p = data / 'btcusdt' / 'aggTrades' / '2026-02-02.parquet'
    p.parent.mkdir(parents=True)
    pq.write_table(pa.table({'timestamp': [1770000000000], 'agg_trade_id': [1]}), p)
    out = tmp_path / 'manifest.json'
    args = ['inspect', '--data-dir', str(data), '--symbol', 'BTCUSDT', '--feed', 'aggTrades', '--from', '2026-02-02', '--to', '2026-02-02', '--out']
    assert main(args + [str(data / 'bad.json')]) == 2
    assert main(args + [str(out)]) == 1
    assert main(['verify', '--manifest', str(out), '--data-dir', str(data)]) == 1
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
    assert main(['verify', '--manifest', str(tmp_path / 'absent'), '--data-dir', str(tmp_path)]) == 1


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


def test_audit_and_legacy_default_clock_match_for_closed_day(tmp_path):
    from backend_nautilus.audit.source_manifest import build_source_manifest as audit_build
    from backend_nautilus.data.source_manifest import build_source_manifest as legacy_build

    p = tmp_path / 'event.parquet'
    pq.write_table(pa.table({'timestamp': [1577923200000], 'agg_trade_id': [1], 'price': [1.0], 'quantity': [1.0], 'is_buyer_maker': [True]}), p)
    kwargs = dict(feed='aggTrades', symbol='BTCUSDT', utc_day='2020-01-02', data_root=tmp_path)
    audit = audit_build(p, **kwargs)
    assert audit == legacy_build(p, **kwargs)
    assert audit['completeness'] == 'closed_utc_day_unverified_coverage'
    assert 'day_open_at_inspection' not in audit['limitations']


def test_dataset_order_and_legacy(tmp_path):
    a, b = {'x': 1}, {'x': 2}
    assert build_dataset_manifest([a, b]) == build_dataset_manifest([b, a])
    assert build_dataset_manifest([a]) != build_dataset_manifest([b])
    assert classify_legacy_cache_artifact(tmp_path / 'old.pkl.gz') == 'LEGACY_UNCERTIFIED'


def test_root_alias_and_dependency_scope(tmp_path):
    import subprocess
    root = tmp_path / 'root'
    root.mkdir()
    alias = tmp_path / 'alias'
    try:
        if os.name == 'nt':
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(alias), str(root)], check=True, capture_output=True)
        else:
            alias.symlink_to(root, target_is_directory=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip('directory link unavailable')
    p = alias / 'btcusdt' / 'klines_1m' / '2026-02-02.parquet'
    p.parent.mkdir(parents=True)
    start = 1770000000000
    start -= start % 86400000
    pq.write_table(pa.table({'open_time': [start + i * 60000 for i in range(1440)], **{k: [1.0] * 1440 for k in ('open', 'high', 'low', 'close', 'volume')}}), p)
    m = build_source_manifest(p, feed='klines_1m', symbol='BTCUSDT', utc_day='2026-02-02', data_root=alias)
    dataset = build_dataset_manifest([m], {'symbol': 'BTCUSDT', 'feeds': ['klines_1m'], 'days': ['2026-02-02']})
    result = verify_manifest(dataset, alias)
    assert result['status'] == 'CERTIFIED_INVENTORY_ONLY'
    assert result['dependency_scope']['complete'] is False
    assert 'aggTrades' in result['dependency_scope']['missing_feeds']
    assert verify_manifest(dataset, alias, profile='cache_build')['status'] == 'SOURCE_INCOMPLETE'


def test_funding_grid_and_invalid_rows(tmp_path):
    p = tmp_path / 'funding.json'
    base = 1769990400000
    rows = [[base + i * 28800000, 0.001] for i in range(6)]
    def inspect(data, symbol='BTCUSDT'):
        p.write_text(json.dumps({'symbol': symbol, 'rows': data}))
        return build_source_manifest(p, feed='funding_rate', symbol='BTCUSDT', utc_day=None, data_root=tmp_path, requested_range=('2026-02-02', '2026-02-03'))
    assert inspect(rows)['completeness'] == 'closed_utc_day_verified'
    bad = inspect(rows[:2] + [[rows[2][0], 0.01]] + rows[3:])
    assert bad['completeness'] == 'partial'
    assert 'funding_rate_out_of_range' in bad['limitations']
    assert inspect([rows[0], rows[-1]])['completeness'] == 'partial'
    for invalid in (rows[:2] + [[rows[2][0], None]] + rows[3:], rows + [rows[-1]], rows + [[1]], rows + [['bad', 1]]):
        m = inspect(invalid)
        assert m['completeness'] == 'partial'
        assert 'funding_cadence_incomplete' in m['limitations']
    m = inspect(rows, 'ETHUSDT')
    assert m['completeness'] == 'partial' and 'symbol_mismatch' in m['limitations']


def test_dataset_wrong_symbol_directory(tmp_path):
    p = tmp_path / 'ethusdt' / 'aggTrades' / '2026-02-02.parquet'
    p.parent.mkdir(parents=True)
    pq.write_table(pa.table({'timestamp': [1770000000000]}), p)
    m = build_source_manifest(p, feed='aggTrades', symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path)
    result = verify_manifest(build_dataset_manifest([m], {'symbol': 'BTCUSDT', 'feeds': ['aggTrades'], 'days': ['2026-02-02']}), tmp_path)
    assert result['status'] == 'SOURCE_INCOMPLETE'
    assert 'integrity' in ' '.join(result['reasons'])


@pytest.mark.parametrize('feed', ['klines_1m', 'oi_history', 'net_positions'])
def test_expected_empty_never_overrides_cadence(tmp_path, feed):
    from backend_nautilus.data.source_manifest import REQUIRED_COLUMNS
    types = {'int': pa.int64(), 'number': pa.float64(), 'bool': pa.bool_(), 'string': pa.string()}
    p = tmp_path / 'empty.parquet'
    pq.write_table(pa.table({k: pa.array([], type=types[v]) for k, v in REQUIRED_COLUMNS[feed].items()}), p)
    m = build_source_manifest(p, feed=feed, symbol='BTCUSDT', utc_day='2026-02-02', data_root=tmp_path, expected_empty=True)
    assert m['completeness'] == 'partial'
    assert 'cadence_slots_incomplete' in m['limitations']
