"""A timed-out bounded step is reported as BLOCKED progress, never a traceback."""
import asyncio
import json
import subprocess

from backend_nautilus.approval import library_execution
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_library_execution import inputs  # noqa: F401


def test_step_timeout_blocks_without_echoing_the_command(inputs, monkeypatch):
    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired(['replay', '--from', '2024-03-01', '--to', '2024-04-01'], 1)
    monkeypatch.setattr(library_execution, 'advance_library_step', timed_out)
    result = asyncio.run(library_execution.execute_library(**inputs))
    assert result == {'status': 'BLOCKED', 'state': 'IDEA', 'steps': 0, 'error': 'step timed out', 'advisories': []}
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_candidate_full('d')['state'] == 'IDEA'
        assert store.list_gate_results('d') == [] and store.list_transitions('d') == []


def test_smoke_timeout_is_recorded_without_the_command_line(inputs, monkeypatch):
    class Expired:
        def __init__(self, *args, **kwargs):
            pass
        def __call__(self, *args, **kwargs):
            raise subprocess.TimeoutExpired(args[0] if args else ['replay', '--from', '2024-01-01'], 1.0)
        def __getattr__(self, name):
            return self.__call__
    for state in ('GENERATED', 'STATIC_VALIDATED'):
        assert asyncio.run(library_execution.execute_library(**inputs))['state'] == state
    monkeypatch.setattr(library_execution, 'BoundedSubprocessRunner', Expired)
    result = asyncio.run(library_execution.execute_library(**inputs))
    assert (result['status'], result['state']) == ('BLOCKED', 'STATIC_VALIDATED')
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        smoke = [row for row in store.list_gate_results('d') if row['gate_id'] == 'smoke']
        assert [row['verdict'] for row in smoke] == ['ENGINE_ERROR']
        assert json.loads(smoke[0]['details_json'])['reason'] == 'smoke replay timed out'
        assert 'Command' not in smoke[0]['details_json'] and '--from' not in smoke[0]['details_json']
