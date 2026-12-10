"""Composed seam: public CLI import/create/run/resume, then read API on the same DB.

Synthetic and isolated: no Replay, no cache, no shared database. It proves the
terminal workflow and the read views agree on one owned store; it is not a
financial certification.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend_nautilus.api import campaign_routes as routes
from backend_nautilus.campaign.store import CampaignStore
from scripts import run_campaign as _cli  # noqa: F401  (binds the public script under test)

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'run_campaign.py'
STRATEGY = 'test_valid_strategy'
YAML = b'''name: test_valid_strategy
direction: LONG
required_conditions:
  - module: general
    indicator: vwap_position_5m
    operator: "=="
    value: "above"
    description: Price above VWAP
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
position_size:
  sizing_mode: fixed_usd
  fixed_usd_amount: 100
# preserve original
'''
BRIEF = dict(symbol='BTCUSDT', timeframe='5m', directions='both', reference_capital=1000,
             sizing={}, execution={}, is_from='2024-01-01', is_to='2024-02-01',
             oos_from='2024-03-01', oos_to='2024-04-01', parameters={}, logic='test')


def invoke(cwd, *args):
    return subprocess.run([sys.executable, '-B', str(SCRIPT), *map(str, args)], cwd=cwd,
        env={**os.environ, 'COLUMNS': '80'}, capture_output=True, text=True, timeout=15)


def compact(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n'


def test_cli_authored_yaml_reaches_read_api_on_the_same_store(tmp_path, monkeypatch):
    sha = hashlib.sha256(YAML).hexdigest()
    (tmp_path / 'strategy.yaml').write_bytes(YAML)
    (tmp_path / 'brief.json').write_text(json.dumps(BRIEF), encoding='utf-8')
    (tmp_path / 'examples.json').write_text(json.dumps({'schema_version': 1,
        'meta': {'strategy_yaml_sha256': sha, 'generated_at': '2024-01-01T00:00:00Z'},
        'examples': [{'example_id': 'e', 'description': 'test',
            'window': {'from': '2024-01-01T00:00:00Z', 'to': '2024-01-02T00:00:00Z'},
            'expectation': 'no_signal'}]}), encoding='utf-8')
    db = tmp_path / 'campaign.db'

    imported = invoke(tmp_path, 'import-yaml', '--yaml', 'strategy.yaml', '--expected-sha256', sha,
        '--strategy-id', STRATEGY, '--brief', 'brief.json', '--db', 'campaign.db')
    assert (imported.returncode, imported.stderr) == (0, '')
    config = json.loads(imported.stdout)['config_id']

    created = invoke(tmp_path, 'create', '--config-id', config, '--campaign-id', 'c',
        '--candidate-id', 'd', '--ts-ms', '0', '--db', 'campaign.db')
    assert (created.returncode, created.stderr) == (0, '')
    assert json.loads(created.stdout)['state'] == 'IDEA'

    run = ['run', '--db', 'campaign.db', '--config-id', config, '--campaign-id', 'c',
        '--candidate-id', 'd', '--staging-root', 'stage', '--results-root', 'results',
        '--examples', 'examples.json', '--smoke-from', '2024-01-01', '--smoke-to', '2024-01-01',
        '--run-timeout-s', '2', '--cleanup-timeout-s', '1', '--max-steps', '1',
        '--actor', 'composed-test', '--ts-ms', '0']
    for state in ('GENERATED', 'STATIC_VALIDATED'):  # second call resumes the first
        step = invoke(tmp_path, *run)
        assert (step.returncode, step.stdout, step.stderr) == (
            0, compact(dict(state=state, status='STEP_LIMIT', steps=1, advisories=[])), '')
    assert not (tmp_path / 'results').exists()  # no Replay, no manufactured evidence

    monkeypatch.setattr(routes, '_DB_PATH', str(db))
    app = FastAPI()
    app.include_router(routes.router)
    before = db.read_bytes()
    with TestClient(app) as client:
        get = lambda path: client.get('/api/campaigns' + path)
        executions = get('/executions')
        page = get('/executions/page')
        results = get('/results')
        results_page = get('/results/page')
        shelf = get('/library')
        exported = get('/library/' + quote(STRATEGY, safe='') + '/versions/' + sha + '/yaml')
        report = get('/c/candidates/d/report')
        run_report = get('/c/candidates/d/run-report')
        transitions = get('/c/candidates/d/transitions')
    assert db.read_bytes() == before  # reads never write the store

    assert executions.status_code == 200
    (row,) = executions.json()
    assert (row['campaign_id'], row['candidate_id'], row['state']) == ('c', 'd', 'STATIC_VALIDATED')
    assert (row['latest_gate']['gate_id'], row['latest_gate']['verdict']) == ('static_validation', 'PASS')
    assert row['integrity_checked'] is False
    (link,) = row['configurations']
    assert (link['config_id'], link['strategy_id'], link['yaml_sha256']) == (config, STRATEGY, sha)
    assert link['entry_cadence'] == '5m'
    assert link['link_status'] in ('REQUESTED_UNVERIFIED', 'YAML_HASH_MATCH')

    assert page.status_code == 200
    assert page.json() == {'items': [row], 'page': 1, 'page_size': 25, 'total': 1, 'total_pages': 1}
    # Held mid-pipeline: neither a terminal outcome nor an inconclusive attempt exists.
    assert (results.status_code, results.json()) == (200, [])
    assert results_page.json() == {'items': [], 'page': 1, 'page_size': 25, 'total': 0, 'total_pages': 0}

    assert shelf.status_code == 200
    (strategy,) = shelf.json()
    (version,) = strategy['versions']
    (configuration,) = version['configurations']
    assert (strategy['strategy_id'], version['yaml_sha256'], configuration['config_id']) == (STRATEGY, sha, config)
    assert [(x['campaign_id'], x['candidate_id']) for x in configuration['links']] == [('c', 'd')]
    assert (exported.status_code, exported.content) == (200, YAML)  # exact bytes, never a path

    assert report.status_code == 200 and report.json()['current_state'] == 'STATIC_VALIDATED'
    assert run_report.status_code == 200
    body = run_report.json()
    assert body['oos_status'] == 'reserved'
    assert 'oos_from' not in body and 'oos_to' not in body
    assert '2024-03-01' not in run_report.text and '2024-04-01' not in run_report.text
    assert transitions.status_code == 200 and len(transitions.json()) == 2

    with CampaignStore(str(db), read_only=True) as store:
        candidate = store.get_candidate_full('d')
        assert candidate['owner_approval_ts_ms'] is None and candidate['approved_params_sha256'] is None
        assert store.get_oos_status('c') == (False, False)
