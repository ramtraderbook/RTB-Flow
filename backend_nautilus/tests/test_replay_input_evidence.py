"""Availability is observational and never inferred from a filename."""
from backend_nautilus.api.replay_input_evidence import describe_inputs, inspect_inputs


def test_unobserved_inputs_remain_unknown_even_if_files_exist(tmp_path):
    (tmp_path / '2026-01-01.parquet').write_bytes(b'not parquet')
    result = describe_inputs('2026-01-01', '2026-01-02')
    assert result == {
        'date_from': '2026-01-01', 'date_to': '2026-01-02',
        'oi': {'status': 'unknown', 'dates_covered': []},
        'force_order': {'status': 'unknown', 'dates_covered': []},
    }


def test_filename_coverage_is_only_present_unverified(tmp_path):
    root = tmp_path / 'btcusdt'
    (root / 'oi_history').mkdir(parents=True)
    (root / 'liquidations').mkdir()
    for day in ('2026-01-01', '2026-01-02'):
        (root / 'oi_history' / f'{day}.parquet').write_bytes(b'not parquet')
    (root / 'liquidations' / '2026-01-01.parquet').write_bytes(b'')
    result = inspect_inputs(tmp_path, '2026-01-01', '2026-01-02')
    assert result['oi']['status'] == 'unusable'
    assert result['oi']['days']['2026-01-01']['status'] == 'unreadable'
    assert result['force_order']['status'] == 'unusable'
    assert result['force_order']['days']['2026-01-02']['status'] == 'missing'
    assert result['force_order']['dates_expected'] == ['2026-01-01', '2026-01-02']


def test_content_certification_and_empty_days(tmp_path):
    import hashlib
    import pyarrow as pa
    import pyarrow.parquet as pq
    root = tmp_path / 'btcusdt'
    oi = root / 'oi_history'
    liq = root / 'liquidations'
    oi.mkdir(parents=True)
    liq.mkdir()
    timestamp = 1767225600000
    for day, value in [('2026-01-01', timestamp), ('2026-01-02', timestamp + 86400000)]:
        pq.write_table(pa.table({'timestamp': [value], 'sum_open_interest': [1.0]}), oi / f'{day}.parquet')
    pq.write_table(pa.table({'timestamp': pa.array([], type=pa.int64())}), liq / '2026-01-01.parquet')
    pq.write_table(pa.table({'timestamp': [timestamp], 'price': [1.0]}), liq / '2026-01-02.parquet')
    result = inspect_inputs(tmp_path, '2026-01-01', '2026-01-02')
    assert result['oi']['status'] == 'verified'
    day = result['oi']['days']['2026-01-01']
    assert day == {'status': 'verified', 'rows': 1, 'first_ts': timestamp, 'last_ts': timestamp, 'sha256': hashlib.sha256((oi / '2026-01-01.parquet').read_bytes()).hexdigest()}
    assert result['force_order']['status'] == 'unusable'
    assert result['force_order']['days']['2026-01-01']['status'] == 'empty'
    assert result['force_order']['days']['2026-01-02']['status'] == 'unreadable'


def test_invalid_feed_payload_is_unreadable(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    root = tmp_path / 'btcusdt'
    oi, liq = root / 'oi_history', root / 'liquidations'
    oi.mkdir(parents=True)
    liq.mkdir()
    stamp = 1767225600000
    for day, value in [('2026-01-01', None), ('2026-01-02', 'bad')]:
        ts = stamp if day.endswith('01') else stamp + 86400000
        pq.write_table(pa.table({'timestamp': [ts], 'sum_open_interest': [value]}), oi / f'{day}.parquet')
        pq.write_table(pa.table({'timestamp': [ts], 'price': [value], 'quantity': [1.0], 'side': ['BUY']}), liq / f'{day}.parquet')
    result = inspect_inputs(tmp_path, '2026-01-01', '2026-01-02')
    for feed in ('oi', 'force_order'):
        assert result[feed]['status'] == 'unusable'
        for day in ('2026-01-01', '2026-01-02'):
            assert result[feed]['days'][day]['status'] == 'unreadable'
            assert result[feed]['days'][day]['reason'] == 'invalid_payload'


def test_missing_directory_and_work_limit(tmp_path, monkeypatch):
    from backend_nautilus.api import replay_input_evidence as evidence
    root = tmp_path / 'btcusdt'
    (root / 'oi_history').mkdir(parents=True)
    (root / 'oi_history' / '2026-01-01.parquet').write_bytes(b'1234')
    monkeypatch.setattr(evidence, '_MAX_BYTES', 3)
    result = inspect_inputs(tmp_path, '2026-01-01', '2026-01-01')
    assert result['oi']['status'] == 'unknown'
    assert result['oi']['days']['2026-01-01']['reason'] == 'file_too_large'
    assert result['force_order']['status'] == 'absent'
    assert result['force_order']['days']['2026-01-01']['status'] == 'missing'


def test_uninspectable_root_is_unknown(tmp_path):
    result = inspect_inputs(tmp_path / 'missing', '2026-01-01', '2026-01-02')
    assert result['oi']['status'] == 'unknown'
    assert result['force_order']['status'] == 'unknown'
