"""Study H is opt-in and registered with the probability engine."""
from backend.probability.studies import registry
from scripts.refresh_probability_books import parse_studies_arg


def test_session_states_registered_with_contract_version():
    study = registry.get_study('H')
    assert study is not None
    assert study.version == '1.0.0'


def test_refresh_all_excludes_h_but_explicit_h_is_selectable():
    assert 'H' not in parse_studies_arg('all')
    assert parse_studies_arg('H') == ['H']


def test_default_refresh_and_g_remain_selectable():
    assert parse_studies_arg('') == ['A', 'B', 'C', 'D', 'E', 'F']
    assert parse_studies_arg('G') == ['G']


def test_build_cli_default_remains_b(monkeypatch):
    import sys
    from scripts.build_probability_book import parse_args
    monkeypatch.setattr(sys, 'argv', ['build_probability_book.py', '--from', '2024-01-01', '--to', '2024-01-02'])
    assert parse_args().study_id == 'B'
