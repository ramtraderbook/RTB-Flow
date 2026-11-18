"""Lab research endpoints use files without Data state."""
import json
import os
import subprocess
import sys
from fastapi.testclient import TestClient
from backend.probability import book_store
from backend.tests.test_research_routes_contract import _make_book


def test_lab_studies_books_and_no_live_without_consumer(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('RTB_LAB_RESEARCH_DATA_PORT', raising=False)
    from backend.lab_app import app
    from backend.api import research_routes
    monkeypatch.setattr(research_routes, '_app_state', None)
    book = _make_book()
    book_store.save_book(book)
    with TestClient(app) as client:
        studies = client.get('/api/research/studies')
        listing = client.get('/api/research/books?study_id=B')
        latest = client.get('/api/research/books/latest?study_id=B')
        detail = client.get(f'/api/research/books/{book.book_id}')
        cell = client.get('/api/research/cells/B/ABOVE_PRIOR_VAH::break_only_one_va_extreme')
        live = [client.get('/api/research/live/' + name) for name in ('context', 'scenarios')]
    assert studies.status_code == 200 and any(s['id'] == 'B' for s in studies.json()['studies'])
    assert listing.status_code == 200 and listing.json()['books'][0]['book_id'] == book.book_id
    assert latest.status_code == 200 and latest.json()['book_id'] == book.book_id
    assert detail.status_code == 200 and detail.json()['book_id'] == book.book_id
    assert cell.status_code == 200 and cell.json()['book_id'] == book.book_id
    assert [r.status_code for r in live] == [404, 404]


def test_opt_in_consumer_owns_each_live_route_once():
    code = ("import json; from backend.lab_app import app; "
            "print(json.dumps([r.path for r in app.routes if r.path.startswith('/api/research/live/')]))")
    result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True,
                            env={**os.environ, 'RTB_LAB_RESEARCH_DATA_PORT': '8000'}, check=True)
    assert sorted(json.loads(result.stdout.splitlines()[-1])) == [
        '/api/research/live/context', '/api/research/live/scenarios']


def test_lab_build_job_launches_and_indexes_without_db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from backend.lab_app import app
    from backend.api import research_routes
    monkeypatch.setattr(research_routes, '_app_state', None)
    monkeypatch.setattr(research_routes, '_resolve_nautilus_python', lambda: 'fake-python')
    book = _make_book()
    commands = []
    class Process:
        pid = 123
        def wait(self): return 0
    def popen(cmd, **kwargs):
        commands.append(cmd)
        book_store.save_book(book)
        kwargs['stdout'].write(json.dumps({'book_id': book.book_id}))
        kwargs['stdout'].flush()
        return Process()
    monkeypatch.setattr(research_routes.subprocess, 'Popen', popen)
    with TestClient(app) as client:
        response = client.post('/api/research/books/build', json={'study_id': 'B', 'date_from': '2026-01-01', 'date_to': '2026-03-31'})
        assert response.status_code == 200
        import time
        for _ in range(100):
            job = client.get('/api/research/jobs/' + response.json()['job_id']).json()
            if job['status'] == 'completed' and job['book_id']: break
            time.sleep(0.01)
        assert job['status'] == 'completed' and job['book_id'] == book.book_id
        assert client.get('/api/research/books/latest?study_id=B').json()['book_id'] == book.book_id
    assert commands and commands[0][1] == 'scripts/build_probability_book.py'
