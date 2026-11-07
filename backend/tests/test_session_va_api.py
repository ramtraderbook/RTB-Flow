"""Offline public research-router contracts for the opt-in session VA book."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import research_routes
from backend.probability import book_store
from backend.tests.test_session_va_book import build, fixture_loader  # noqa: F401


def test_latest_and_exact_g_roundtrip_and_legacy_b(monkeypatch, fixture_loader):
    root = fixture_loader
    g = build('G', root)
    b = build('B', root)
    for book in (g, b):
        book_store.save_book(book, root=root)
    load, listing = book_store.load_book, book_store.list_books
    monkeypatch.setattr(book_store, 'load_book', lambda study, book: load(study, book, root=root))
    monkeypatch.setattr(book_store, 'list_books', lambda study: listing(study, root=root))
    monkeypatch.setattr(research_routes, '_app_state', None)
    app = FastAPI()
    app.include_router(research_routes.router)
    with TestClient(app) as client:
        assert 'G' in [s['id'] for s in client.get('/api/research/studies').json()['studies']]
        latest = client.get('/api/research/books/latest', params={'study_id': 'G'})
        assert latest.status_code == 200
        expected = g.to_dict()
        expected['disclaimer'] = research_routes.DISCLAIMER
        assert latest.json() == expected
        assert latest.json()['session_va'] == g.session_va.to_dict()
        exact = client.get('/api/research/books/' + latest.json()['book_id'])
        assert exact.status_code == 200
        expected['pagination'] = {'page': 1, 'page_size': 50, 'total_cells': len(g.cells)}
        expected['cells'] = expected['cells'][:50]
        assert exact.json() == expected
        legacy = client.get('/api/research/books/latest', params={'study_id': 'B'})
        assert legacy.status_code == 200
        assert legacy.json() == {**b.to_dict(), 'disclaimer': research_routes.DISCLAIMER}
        assert 'session_va' not in legacy.json()
        assert 'session_va' not in client.get('/api/research/books/' + b.book_id).json()
        # Discovery is most-recent-build, not a data-freshness gate: this
        # intentionally old fixture is returned with its original range.
        assert latest.json()['data_range'] == g.data_range
        assert client.get('/api/research/books/latest', params={'study_id': 'unknown'}).status_code == 404
        assert client.get('/api/research/books/latest').status_code == 422
        assert client.get('/api/research/books/G__missing').status_code == 404
        assert client.get('/api/research/books/latest', params={'study_id': '../G'}).status_code == 400
