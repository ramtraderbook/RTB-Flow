"""Offline integration contracts for the opt-in session VA book."""
import copy

import pytest

from backend.probability import book_store, runner
from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.studies import registry
from backend.probability.types import ProbabilityBook


@pytest.fixture
def fixture_loader(monkeypatch, tmp_path):
    start = date_str_to_day_start_ms('2026-04-03')
    prior = [(start, {'val_1D': 90, 'vpoc_1D': 100, 'vah_1D': 110})]
    bars = [(start + (i + 1) * 300_000, {
        'ohlcv_5m_open': 100, 'ohlcv_5m_high': 111 if i == 1 else 101,
        'ohlcv_5m_low': 99, 'ohlcv_5m_close': 100,
    }) for i in range(288)]
    def resolve(day, **kwargs):
        assert kwargs['data_dir'] == str(tmp_path)
        return prior if day == '2026-04-02' else bars if day == '2026-04-03' else []
    monkeypatch.setattr(runner, '_resolve_day_snapshots', resolve)
    return tmp_path


def build(study, root):
    return runner.build_book(study_id=study, date_from='2026-04-03', date_to='2026-04-03',
                             seed=1, min_n=1, data_dir=str(root), source='klines')


def test_g_build_roundtrip_and_determinism(fixture_loader):
    assert registry.get_study('G').version == '1.0.0'
    book = build('G', fixture_loader)
    wire = book.to_dict()
    detail = wire['session_va']
    assert detail['provenance']['source'] == 'klines'
    assert detail['direction']['zones']['vpoc']['counts']['identifiable'] == 1
    assert detail['direction']['zones']['vpoc']['years']['2026']['counts']['identifiable'] == 1
    assert detail['post_touch']['zones']['vpoc']['reach']['counts']['reached'] == 1
    assert wire == build('G', fixture_loader).to_dict()
    book_store.save_book(book, root=fixture_loader)
    assert book_store.load_book('G', book.book_id, root=fixture_loader).to_dict() == wire


def test_invalid_detail_rejected(fixture_loader):
    wire = build('G', fixture_loader).to_dict()
    wire['session_va']['provenance']['source'] = {'secret': 'not accepted'}
    with pytest.raises((ValueError, TypeError)):
        ProbabilityBook.from_dict(wire)


def test_missing_source_is_not_fabricated(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, '_resolve_day_snapshots', lambda *args, **kwargs: [])
    book = build('G', tmp_path)
    assert book.session_va.direction['counts']['missing_context'] == 1
    assert not book.session_va.direction['zones']['vpoc']['cells']
    assert book.session_va.post_touch['counts']['missing_context'] == 1


def test_partial_prior_day_is_unavailable(monkeypatch, tmp_path):
    start = date_str_to_day_start_ms('2026-04-03')
    def resolve(day, **kwargs):
        if day == '2026-04-02':
            return [(start - 300_000, {'val_1D': 90, 'vpoc_1D': 100, 'vah_1D': 110})]
        return [(start + 300_000, {'ohlcv_5m_open': 100})]
    monkeypatch.setattr(runner, '_resolve_day_snapshots', resolve)
    book = build('G', tmp_path)
    assert book.session_va.direction['counts']['missing_context'] == 1


def test_detail_rejects_unknown_metadata_and_non_g(fixture_loader):
    wire = build('G', fixture_loader).to_dict()
    wire['session_va']['provenance']['arbitrary'] = 'not allowed'
    with pytest.raises(ValueError):
        ProbabilityBook.from_dict(wire)
    wire = build('G', fixture_loader).to_dict()
    wire['study_id'] = 'B'
    with pytest.raises(ValueError):
        ProbabilityBook.from_dict(wire)


def test_legacy_b_build_omits_new_field(fixture_loader):
    book = build('B', fixture_loader)
    wire = book.to_dict()
    assert 'session_va' not in wire
    assert book.cells
    assert any(cell.filters.get('opening_context') == 'INSIDE_PRIOR_VA' for cell in book.cells)
    assert ProbabilityBook.from_dict(copy.deepcopy(wire)).to_dict() == wire
