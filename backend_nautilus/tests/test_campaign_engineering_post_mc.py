"""Synthetic-only continuation of the engineering composition; never dispatch OOS."""
import asyncio
import hashlib
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend_nautilus.api import campaign_routes as routes
from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_engineering_composition import (
    CAMPAIGN, CANDIDATE, STRATEGY, IS_FROM, IS_TO, compose_engineering_candidate,
)

NOW = 1767225600000


class NoDispatch:
    async def spawn(self, **kwargs):
        pytest.fail('post-MC gates must not dispatch a job')


def _receipt(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, sort_keys=True).encode()
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _advance(store, root):
    driver = CampaignDriver(store, campaign_id=CAMPAIGN, candidate_id=CANDIDATE,
        strategy_name=STRATEGY, strategies_dir=str(root / 'strategies'),
        results_root=str(root / 'results'), logs_dir=str(root / 'logs'), job_manager=NoDispatch())
    return asyncio.run(driver.advance(now_ms=NOW, poll_interval_s=0, stage_inputs=StageInputs(
        results_root=str(root / 'scenario-receipts'), latency_results_root=str(root / 'latency-receipts'))))


@pytest.mark.parametrize('latency_pass', [True, False])
def test_post_mc_receipts_survive_reopen_without_dispatch(tmp_path, monkeypatch, latency_pass):
    evidence = compose_engineering_candidate(tmp_path, monkeypatch)
    meta = {'strategy': STRATEGY, 'strategy_yaml_sha256': evidence['yaml_sha256'],
            'generated_at': '2026-01-01T00:00:00Z'}
    scenario_sha = _receipt(tmp_path / 'scenario-receipts' / f'scenarios_{STRATEGY}_synthetic' / 'scenarios.json',
        {'meta': meta, 'run': {'date_from': IS_FROM, 'date_to': IS_TO}, 'promotion_gate': 'ROBUST'})
    latency_sha = _receipt(tmp_path / 'latency-receipts' / f'{STRATEGY}_synthetic' / 'summary.json',
        {'meta': meta, 'verdict': {'passes_latency_gate': latency_pass}})
    with CampaignStore(evidence['db_path'], create=False) as store:
        before_dispatches = store.list_dispatches(CAMPAIGN)
        result = _advance(store, tmp_path)
        assert (result.gate_id, result.verdict.value, result.artifact_sha256) == ('scenarios', 'PASS', scenario_sha)
        assert store.get_candidate(CANDIDATE)['state'] == 'SCENARIOS_PASSED'
    with CampaignStore(evidence['db_path'], create=False) as store:
        result = _advance(store, tmp_path)
        assert (result.gate_id, result.verdict.value, result.artifact_sha256) == (
            'latency', 'PASS' if latency_pass else 'FAIL', latency_sha)
        state = store.get_candidate(CANDIDATE)['state']
        assert state == ('LATENCY_PASSED' if latency_pass else 'CANDIDATE_REJECTED')
        assert store.list_dispatches(CAMPAIGN) == before_dispatches
        assert store.get_oos_status(CAMPAIGN) == (False, False)
        history = [(r['from_state'], r['to_state'], r['gate_result_id']) for r in store.list_transitions(CANDIDATE)]
        rows = {r['gate_id']: r for r in store.list_gate_results(CANDIDATE)}
        assert rows['scenarios']['artifact_sha256'] == scenario_sha
        assert rows['latency']['artifact_sha256'] == latency_sha
        assert history[:len(evidence['history'])] == evidence['history']
        assert [(a, b) for a, b, _ in history[-2:]] == [
            ('MONTE_CARLO_PASSED', 'SCENARIOS_PASSED'), ('SCENARIOS_PASSED', state)]
    monkeypatch.setattr(routes, '_DB_PATH', evidence['db_path'])
    app = FastAPI()
    app.include_router(routes.router)
    prefix = f'/api/campaigns/{CAMPAIGN}/candidates/{CANDIDATE}'
    with TestClient(app) as client:
        transitions = client.get(prefix + '/transitions')
        report = client.get(prefix + '/report')
    assert transitions.status_code == 200
    assert [(r['from_state'], r['to_state'], r['gate_result_id']) for r in transitions.json()] == history
    assert report.status_code == 200, report.text
    assert report.json()['current_state'] == state
    # Stop here: a further advance would dispatch the reserved OOS stage.
