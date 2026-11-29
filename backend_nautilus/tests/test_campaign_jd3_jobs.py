"""Malformed job results must be omitted, never turned into a 500."""
import pytest

from backend_nautilus.api.campaign_actions import _public_job
from backend_nautilus.tests.test_campaign_performance import setup  # noqa: F401


@pytest.mark.parametrize('status', ['AWAITING_OWNER', 'OPTIMIZED', 'AWAITING_EVIDENCE'])
@pytest.mark.parametrize('action', [{'path': 'C:/private'}, ['C:/private'], 3])
def test_unhashable_or_non_text_next_action_is_dropped(status, action):
    record = {'job_id': 'j1', 'status': 'done', 'result': {
        'status': status, 'kind': 'paper', 'config_id': 'a' * 64, 'next_action': action}}
    public = _public_job(record)
    assert public['result']['status'] == status
    assert 'next_action' not in public['result']
    assert 'C:/private' not in repr(public)


def test_job_reads_redact_reserved_window(setup, monkeypatch):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    from backend_nautilus.api import campaign_actions
    setup  # configures the campaign DB with the reserved window 2026-05-01..2026-05-31
    record = {'job_id': 'j1', 'campaign_id': 'camp1', 'candidate_id': 'cand-2026-05-01-20260531', 'status': 'done', 'result': None}
    monkeypatch.setattr(campaign_actions.job_runner, 'list', lambda campaign_id: [record])
    monkeypatch.setattr(campaign_actions.job_runner, 'get', lambda job_id: record)
    app = FastAPI()
    app.include_router(campaign_actions.router)
    client = TestClient(app)
    for url in ('/api/campaigns/jobs', '/api/campaigns/jobs/j1'):
        r = client.get(url, params={'campaign_id': 'camp1'})
        assert r.status_code == 200, (url, r.text)
        assert '2026-05-01' not in r.text and '20260531' not in r.text
