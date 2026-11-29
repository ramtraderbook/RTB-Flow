"""Malformed job results must be omitted, never turned into a 500."""
import pytest

from backend_nautilus.api.campaign_actions import _public_job


@pytest.mark.parametrize('status', ['AWAITING_OWNER', 'OPTIMIZED', 'AWAITING_EVIDENCE'])
@pytest.mark.parametrize('action', [{'path': 'C:/private'}, ['C:/private'], 3])
def test_unhashable_or_non_text_next_action_is_dropped(status, action):
    record = {'job_id': 'j1', 'status': 'done', 'result': {
        'status': status, 'kind': 'paper', 'config_id': 'a' * 64, 'next_action': action}}
    public = _public_job(record)
    assert public['result']['status'] == status
    assert 'next_action' not in public['result']
    assert 'C:/private' not in repr(public)
