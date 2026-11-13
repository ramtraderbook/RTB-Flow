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
    assert result['oi']['status'] == 'present_unverified'
    assert result['force_order']['status'] == 'partial'
    assert result['force_order']['dates_covered'] == ['2026-01-01']
    assert result['force_order']['dates_expected'] == ['2026-01-01', '2026-01-02']


def test_uninspectable_root_is_unknown(tmp_path):
    result = inspect_inputs(tmp_path / 'missing', '2026-01-01', '2026-01-02')
    assert result['oi']['status'] == 'unknown'
    assert result['force_order']['status'] == 'unknown'
