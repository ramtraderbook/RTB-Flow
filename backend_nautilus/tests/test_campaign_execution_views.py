import json

import pytest

from backend_nautilus.campaign import machine
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore


@pytest.fixture
def store(tmp_path):
    db = tmp_path / 'campaign.db'
    with CampaignStore(str(db)) as writable:
        writable.ensure_schema()
        for name in ('early', 'paper', 'pending'):
            writable.create_campaign(campaign_id=name, candidate_id=name + '-c',
                created_at_ms=0, symbol='BTCUSDT', brief_json='{}',
                is_from='2026-01-01', is_to='2026-01-31',
                oos_from='2026-02-01', oos_to='2026-02-28')
        writable.compare_and_swap_transition(campaign_id='early', candidate_id='early-c',
            from_state='IDEA', to_state='CANDIDATE_REJECTED', ts_ms=0,
            actor='synthetic', reason='private/path 2026-02-01')
        writable.compare_and_swap_transition(campaign_id='paper', candidate_id='paper-c',
            from_state='IDEA', to_state='APPROVED_FOR_PAPER', ts_ms=0, actor='synthetic')
        for verdict in (Verdict.INCONCLUSIVE, Verdict.ENGINE_ERROR, Verdict.INCONCLUSIVE):
            machine.apply_gate_result(writable, GateResult(gate_id='wfo', campaign_id='pending',
                candidate_id='pending-c', verdict=verdict, artifact_path='private/path',
                artifact_sha256=None, details={'reason': '2026-02-01 private/path'},
                produced_at_ms=0), ts_ms=0)
    with CampaignStore(str(db), read_only=True) as readonly:
        with readonly.read_snapshot():
            yield readonly


def test_execution_index_includes_legacy_rejection_and_latest_attempt_safely(store):
    from backend_nautilus.campaign.execution_views import list_executions
    before = [(dict(c), [dict(r) for r in store.list_gate_results(c['candidate_id'])],
               [dict(r) for r in store.list_transitions(c['candidate_id'])])
              for campaign in store.list_campaigns()
              for c in store.list_candidates_for_campaign(campaign['campaign_id'])]
    rows = list_executions(store)
    assert {row['candidate_id'] for row in rows} == {'early-c', 'paper-c', 'pending-c'}
    pending = next(row for row in rows if row['candidate_id'] == 'pending-c')
    assert pending['latest_stage_run'] is None
    assert pending['state'] == 'IDEA'
    assert pending['latest_gate'] == {'gate_result_id': 3, 'gate_id': 'wfo', 'verdict': 'INCONCLUSIVE'}
    assert all(row['integrity_checked'] is False for row in rows)
    serialized = json.dumps(rows)
    assert '2026-02-01' not in serialized and 'private/path' not in serialized
    after = [(dict(c), [dict(r) for r in store.list_gate_results(c['candidate_id'])],
              [dict(r) for r in store.list_transitions(c['candidate_id'])])
             for campaign in store.list_campaigns()
             for c in store.list_candidates_for_campaign(campaign['campaign_id'])]
    assert before == after
    assert store.get_oos_status('pending') == (False, False)


def test_populated_latest_stage_run_matches_paged_projection(tmp_path):
    from backend_nautilus.campaign.execution_views import list_executions
    from backend_nautilus.campaign.paged_views import page_index
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.tests.test_campaign_driver_stage_runs import Probe

    db = str(tmp_path / 'runs.db')
    with CampaignStore(db) as writable:
        writable.ensure_schema()
        writable.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=0,
            symbol='BTCUSDT', brief_json='{}', is_from='2026-01-01', is_to='2026-01-31',
            oos_from='2026-02-01', oos_to='2026-02-28')
    with CampaignStore(db) as writable:
        writable.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='cribado',
            verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=1)
    runs = StageRunStore(db, lambda: 100, Probe())
    runs.claim('c', 'd', 'cribado', 'plan', 'input', 'owner', 1000, deadline_ms=500)
    with CampaignStore(db, read_only=True) as readonly, readonly.read_snapshot():
        rows = list_executions(readonly)
        page = page_index(readonly, results=False, page=1, page_size=25, q=None, state=None, sort='newest')
    assert rows[0]['latest_stage_run'] == {'stage': 'cribado', 'status': 'SPAWNING',
        'attempt': 1, 'heartbeat_at_ms': 100, 'deadline_at_ms': 500}
    assert rows[0]['search_cost'] == {'trials': 1, 'selection_trials': 1, 'validation_runs': 0,
        'sources': {'c': 'historical'}, 'scope_note': 'search cost counts this database only',
        'by_stage_family': {'cribado': 1, 'replay': 0}}
    assert page['items'] == rows


def test_results_distinguish_candidate_states_from_all_historical_attempts(store):
    from backend_nautilus.campaign.execution_views import list_results
    rows = list_results(store)
    candidates = {r['candidate_id']: r for r in rows if r['kind'] == 'candidate_result'}
    assert {k: v['candidate_outcome'] for k, v in candidates.items()} == {
        'early-c': 'CANDIDATE_REJECTED', 'paper-c': 'APPROVED_FOR_PAPER'}
    attempts = [r for r in rows if r['kind'] == 'gate_attempt']
    assert [(r['gate_result_id'], r['verdict']) for r in attempts] == [(1, 'INCONCLUSIVE'), (3, 'INCONCLUSIVE')]
    assert all(r['candidate_id'] == 'pending-c' and r['campaign_id'] == 'pending'
               and r['candidate_outcome'] is None and r['currentness'] == 'unknown'
               and r['integrity_checked'] is False for r in attempts)
    assert 'private/path' not in json.dumps(rows) and '2026-02-01' not in json.dumps(rows)


def test_optimization_gate_is_visible_in_both_indexes(tmp_path):
    from backend_nautilus.campaign.execution_views import list_executions, list_results
    from backend_nautilus.campaign.paged_views import page_index
    db = str(tmp_path / 'optimization.db')
    with CampaignStore(db) as store:
        store.ensure_schema()
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=0,
            symbol='BTCUSDT', brief_json='{}', is_from='2026-01-01', is_to='2026-01-31',
            oos_from='2026-02-01', oos_to='2026-02-28')
        store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='optimization',
            verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps({'dispatches': []}), produced_at_ms=1)
    with CampaignStore(db, read_only=True) as store, store.read_snapshot():
        execution = list_executions(store)
        assert execution[0]['latest_gate']['gate_id'] == 'optimization'
        assert page_index(store, results=False, page=1, page_size=10, q=None, state=None, sort='newest')['items'] == execution
        assert list_results(store)[0]['gate_id'] == 'optimization'
        assert page_index(store, results=True, page=1, page_size=10, q=None, state=None, sort='newest')['items'][0]['gate_id'] == 'optimization'


def test_no_evidence_never_creates_result(store):
    from backend_nautilus.campaign.execution_views import list_results
    assert not any(r['candidate_id'] == 'pending-c' and r['kind'] == 'candidate_result'
                   for r in list_results(store))
