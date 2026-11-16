"""Public paged index contract on isolated synthetic stores."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend_nautilus.api import campaign_routes as routes
from backend_nautilus.campaign import execution_views
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_read_api import context, inventory, public_state


@pytest.mark.parametrize('name', ['executions', 'results'])
def test_sql_page_not_legacy_full_index(context, monkeypatch, name):
    def forbidden(*args, **kwargs):
        raise AssertionError('full index called')
    monkeypatch.setattr(execution_views, 'list_' + name, forbidden)
    with TestClient(context['app']) as client:
        page = client.get('/api/campaigns/' + name + '/page', params={'page_size': 1}).json()
        empty = client.get('/api/campaigns/' + name + '/page', params={'page_size': 1, 'page': 10}).json()
    assert len(page['items']) == 1
    assert page['total'] == (1 if name == 'executions' else 2)
    assert page['total_pages'] == page['total']
    assert empty['items'] == [] and empty['total'] == page['total']


@pytest.mark.parametrize('name', ['executions', 'results'])
def test_search_filter_and_order(context, name):
    with TestClient(context['app']) as client:
        url = '/api/campaigns/' + name + '/page'
        assert client.get(url, params={'q': context['identity'].upper(), 'state': 'IDEA'}).json()['total'] > 0
        assert client.get(url, params={'q': '%'}).json()['total'] == 0
        assert client.get(url, params={'state': 'CANDIDATE_REJECTED'}).json()['total'] == 0
        oldest = client.get(url, params={'sort': 'oldest'}).json()['items']
        newest = client.get(url, params={'sort': 'newest'}).json()['items']
    if name == 'results':
        assert [x['gate_result_id'] for x in oldest] == [1, 3]
        assert [x['gate_result_id'] for x in newest] == [3, 1]
        assert all(x['kind'] == 'gate_attempt' and x['currentness'] == 'unknown' and x['candidate_outcome'] is None for x in oldest)


@pytest.mark.parametrize('name', ['executions', 'results'])
def test_offpage_orphan_is_refused(context, name):
    with sqlite3.connect(str(context['db'])) as conn:
        conn.execute('UPDATE campaign_strategy_links SET config_id = ?', ('f' * 64,))
    before = inventory(context)
    with TestClient(context['app']) as client:
        response = client.get('/api/campaigns/' + name + '/page', params={'q': 'no match'})
    assert response.status_code == 409
    assert response.json() == {'detail': 'invalid library integrity'}
    assert inventory(context) == before


@pytest.mark.parametrize('name', ['executions', 'results'])
def test_invalid_queries_precede_database_open(context, monkeypatch, name):
    before = public_state(context), inventory(context)
    def forbidden():
        raise AssertionError('opened database')
    with monkeypatch.context() as patch:
        patch.setattr(routes, '_open_store', forbidden)
        with TestClient(context['app']) as client:
            for params in ({'page': 0}, {'page': 100000000000000000000}, {'page_size': 101},
                           {'q': 'x'*129}, {'state': 'x'*129}, {'sort': 'bad'}):
                assert client.get('/api/campaigns/' + name + '/page', params=params).status_code == 422
    assert (public_state(context), inventory(context)) == before


def test_terminal_and_historical_results_are_distinct(context):
    with CampaignStore(str(context['db'])) as store:
        store.compare_and_swap_transition(campaign_id=context['campaign'], candidate_id=context['candidate'],
            from_state='IDEA', to_state='CANDIDATE_REJECTED', ts_ms=1, actor='fixture')
    with TestClient(context['app']) as client:
        rows = client.get('/api/campaigns/results/page').json()['items']
    terminal = [r for r in rows if r['kind'] == 'candidate_result']
    attempts = [r for r in rows if r['kind'] == 'gate_attempt']
    assert len(terminal) == 1 and terminal[0]['candidate_outcome'] == 'CANDIDATE_REJECTED'
    assert len(attempts) == 2 and all(r['currentness'] == 'unknown' for r in attempts)


@pytest.mark.parametrize('name', ['executions', 'results'])
def test_missing_database_is_not_created(context, monkeypatch, tmp_path, name):
    missing = tmp_path / 'missing.db'
    monkeypatch.setattr(routes, '_DB_PATH', str(missing))
    with TestClient(context['app']) as client:
        response = client.get('/api/campaigns/' + name + '/page')
    assert response.status_code == 503 and not missing.exists()


@pytest.mark.parametrize('gate_id,verdict,error', [
    ('invalid_gate', 'ENGINE_ERROR', 'invalid gate identifier'),
    ('wfo', 'invalid_verdict', 'invalid gate verdict'),
])
@pytest.mark.parametrize('params', [{}, {'q': 'no match', 'page': 9}])
def test_paged_results_preserve_gate_integrity_refusals(context, gate_id, verdict, error, params):
    with CampaignStore(str(context['db'])) as store:
        store.record_gate_evidence_only(campaign_id=context['campaign'],
            candidate_id=context['candidate'], gate_id=gate_id, verdict=verdict,
            artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=0)
    before = public_state(context), inventory(context)
    with TestClient(context['app']) as client:
        for url in ('/api/campaigns/results', '/api/campaigns/results/page'):
            response = client.get(url, params=params)
            assert response.status_code == 409
            assert response.json() == {'detail': error}
    assert (public_state(context), inventory(context)) == before


def test_execution_page_does_not_hydrate_gate_history(context, monkeypatch):
    before = public_state(context), inventory(context)
    with TestClient(context['app']) as client:
        expected = client.get('/api/campaigns/executions').json()
        with monkeypatch.context() as patch:
            def forbidden(*args, **kwargs):
                raise AssertionError('unbounded history hydration')
            patch.setattr(CampaignStore, 'list_gate_results', forbidden)
            response = client.get('/api/campaigns/executions/page', params={'page_size': 1})
        assert response.status_code == 200
        assert response.json()['items'] == expected
    assert (public_state(context), inventory(context)) == before


@pytest.mark.parametrize('url', ['/executions', '/results', '/executions/page', '/results/page'])
def test_candidate_without_campaign_is_refused_not_hidden(context, url):
    with sqlite3.connect(str(context['db'])) as conn:
        conn.execute('DELETE FROM campaigns')
    before = inventory(context)
    with TestClient(context['app']) as client:
        response = client.get('/api/campaigns' + url)
    assert response.status_code == 409
    assert response.json() == {'detail': 'invalid candidate campaign'}
    assert inventory(context) == before


def test_legacy_arrays_remain_unchanged(context):
    before = public_state(context), inventory(context)
    with TestClient(context['app']) as client:
        for name in ('executions', 'results'):
            legacy = client.get('/api/campaigns/' + name)
            page = client.get('/api/campaigns/' + name + '/page')
            assert legacy.status_code == page.status_code == 200
            assert sorted(legacy.json(), key=str) == sorted(page.json()['items'], key=str)
    assert (public_state(context), inventory(context)) == before
