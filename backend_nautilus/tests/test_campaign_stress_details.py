"""Synthetic, read-only Lab stress evidence contract."""
import hashlib
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient
from backend_nautilus.campaign import library
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.library_runner import staged_strategy_name
from backend_nautilus.campaign.store import CampaignStore

URL = '/api/campaigns/c/candidates/d/stress-details'


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    db = tmp_path / 'campaign.db'
    root = tmp_path / 'results'
    root.mkdir()
    brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
        reference_capital=1000, sizing={}, execution={}, is_from='2026-01-01',
        is_to='2026-02-01', oos_from='2026-02-02', oos_to='2026-03-01',
        parameters={}, logic='test')
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
        yaml = b'name: test\nparameters: {period: 5}\n'
        digest = hashlib.sha256(yaml).hexdigest()
        library.import_strategy_version(store, 'test', yaml, digest)
        config = library.register_strategy_config(store, digest, brief)
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
            is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to)
        library.attach_config_to_candidate(store, config, 'c', 'd')
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_candidates SET yaml_sha256=?, params_json=?", (digest, '{"period":5}'))
    monkeypatch.setenv('RTB_DB_PATH', str(db))
    monkeypatch.setattr('backend_nautilus.api.campaign_actions._RESULTS_ROOT', root)
    from backend.lab_app import create_lab_app
    with TestClient(create_lab_app()) as client:
        yield client, db, root, digest, staged_strategy_name(config, 'c', 'd')


def insert(ctx, kind, payload, *, verdict='PASS', details=None):
    _, db, root, _, strategy = ctx
    directory = root / (('scenarios_' if kind == 'scenarios' else '') + strategy + '_run')
    directory.mkdir(exist_ok=True)
    path = directory / ('scenarios.json' if kind == 'scenarios' else 'summary.json')
    raw = json.dumps(payload).encode()
    path.write_bytes(raw)
    with sqlite3.connect(db) as con:
        gid = con.execute("INSERT INTO campaign_gate_results (campaign_id,candidate_id,gate_id,verdict,artifact_path,artifact_sha256,details_json,produced_at_ms) VALUES ('c','d',?,?,?,?,?,0)",
            (kind, verdict, str(path), hashlib.sha256(raw).hexdigest(), json.dumps(details or {}))).lastrowid
        target = 'SCENARIOS_PASSED' if kind == 'scenarios' else 'LATENCY_PASSED'
        source = 'SENSITIVITY_PASSED' if kind == 'scenarios' else 'SCENARIOS_PASSED'
        con.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,actor,ts_ms,gate_result_id) VALUES ('c','d',?,?, 'test',0,?)", (source, target, gid))
    return path


def samples(ctx):
    _, _, _, digest, strategy = ctx
    meta = {'strategy': strategy, 'strategy_yaml_sha256': digest, 'private': 'private-marker'}
    scenario = {'schema_version': 'scenarios/2', 'meta': meta,
        'run': {'strategy': strategy, 'date_from': '2026-01-01', 'date_to': '2026-02-01'},
        'promotion_gate': 'CAUTION', 'scenarios': [{'name': 'fee_shock',
        'baseline_metrics': {'total_pnl': 100}, 'stressed_metrics': {'total_pnl': 85},
        'retention_pct': .85, 'passed': True, 'private': 'private-marker'},
        {'name': 'slippage_5x', 'baseline_metrics': {'total_pnl': 100},
         'stressed_metrics': {'total_pnl': 79}, 'retention_pct': .79, 'passed': False}]}
    latency = {'meta': {**meta, 'date_from': '2026-01-01', 'date_to': '2026-02-01',
        'exit_model': 'bar_close_heuristic', 'latencies': [0.0, 30.0, 80.0]},
        'verdict': {'judged_tier_ms': 80.0, 'passes_latency_gate': True},
        'cells': [{'latency_ms': n, 'total_pnl': 100-n, 'total_trades': 20,
                   'win_rate': 80, 'max_drawdown_pct': 4} for n in (0.0, 30.0, 80.0)]}
    return scenario, latency


def test_details_and_no_writes(ctx):
    client, db, root, _, _ = ctx
    scenario, latency = samples(ctx)
    insert(ctx, 'scenarios', scenario, details={'accept_caution_opt_in': True})
    insert(ctx, 'latency', latency)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_transitions SET from_state='MONTE_CARLO_PASSED' WHERE to_state='SCENARIOS_PASSED'")
    before = db.read_bytes(), sorted((str(p.relative_to(root)), p.read_bytes()) for p in root.rglob('*.json'))
    r = client.get(URL)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['scenarios']['gate_verdict'] == 'PASS'
    assert body['scenarios']['receipt_verdict'] == 'CAUTION'
    assert body['scenarios']['accept_caution_opt_in'] is True
    assert body['scenarios']['rows'] == [
        {'name': 'fee_shock', 'baseline_pnl': 100, 'stressed_pnl': 85, 'retention_ratio': .85, 'passed': True},
        {'name': 'slippage_5x', 'baseline_pnl': 100, 'stressed_pnl': 79, 'retention_ratio': .79, 'passed': False}]
    assert body['latency']['judged_tier_ms'] == 80.0
    assert [c['latency_ms'] for c in body['latency']['cells']] == [0, 30, 80]
    assert body['latency']['exit_model'] == 'bar_close_heuristic'
    assert 'private-marker' not in r.text and str(root) not in r.text
    assert before == (db.read_bytes(), sorted((str(p.relative_to(root)), p.read_bytes()) for p in root.rglob('*.json')))


def test_unavailable_and_lab_only(ctx):
    client, db, _, _, _ = ctx
    r = client.get(URL)
    assert r.status_code == 200 and r.json()['scenarios'] is None and r.json()['latency'] is None
    from backend_nautilus.api.campaign_routes import router
    assert not any(getattr(route, 'path', '').endswith('/stress-details') for route in router.routes)
    scenario, _ = samples(ctx)
    insert(ctx, 'scenarios', scenario, details={'accept_caution_opt_in': True})
    with sqlite3.connect(db) as con:
        con.execute('DELETE FROM campaign_strategy_links')
    assert client.get(URL).json()['scenarios'] is None


@pytest.mark.parametrize('bad', ['hash', 'strategy', 'yaml', 'window', 'transition', 'outside', 'traversal', 'reserved'])
def test_reject_bad_evidence_before_disclosure(ctx, bad, tmp_path, monkeypatch):
    client, db, root, _, _ = ctx
    scenario, _ = samples(ctx)
    if bad == 'strategy': scenario['meta']['strategy'] = 'other'
    if bad == 'yaml': scenario['meta']['strategy_yaml_sha256'] = 'a' * 64
    if bad == 'window': scenario['run']['date_to'] = '2026-02-02'
    path = insert(ctx, 'scenarios', scenario, details={'accept_caution_opt_in': True})
    if bad == 'hash': path.write_bytes(b'{}')
    if bad == 'transition':
        with sqlite3.connect(db) as con: con.execute('UPDATE campaign_transitions SET to_state=?', ('LATENCY_PASSED',))
    if bad in ('outside', 'traversal', 'reserved'):
        other = tmp_path / 'outside.json' if bad == 'outside' else root / ('oos.json' if bad == 'reserved' else '../outside.json')
        with sqlite3.connect(db) as con: con.execute('UPDATE campaign_gate_results SET artifact_path=?', (str(other),))
    if bad in ('outside', 'traversal', 'reserved'):
        from pathlib import Path
        real_read = Path.read_bytes
        def tracked(path):
            assert path != other, 'outside or reserved evidence was opened'
            return real_read(path)
        monkeypatch.setattr(Path, 'read_bytes', tracked)
    before = db.read_bytes()
    r = client.get(URL)
    assert r.status_code == 409 and 'private-marker' not in r.text
    assert db.read_bytes() == before


def test_binding_mismatch_is_refused(ctx):
    client, db, _, _, _ = ctx
    scenario, _ = samples(ctx)
    insert(ctx, 'scenarios', scenario, details={'accept_caution_opt_in': True})
    with sqlite3.connect(db) as con: con.execute("UPDATE campaign_candidates SET params_json='{}'")
    assert client.get(URL).status_code == 409


def test_latency_missing_tier_rejected(ctx):
    client, _, _, _, _ = ctx
    _, latency = samples(ctx)
    latency['cells'].pop()
    insert(ctx, 'latency', latency)
    assert client.get(URL).status_code == 409


def test_custom_producer_scenario_names(ctx):
    client, db, _, _, _ = ctx
    scenario, _ = samples(ctx)
    scenario['scenarios'][0]['name'] = 'fee_x3'
    scenario['scenarios'][1]['name'] = 'slippage_x10'
    insert(ctx, 'scenarios', scenario, details={'accept_caution_opt_in': True})
    before = db.read_bytes()
    r = client.get(URL)
    assert r.status_code == 200 and [x['name'] for x in r.json()['scenarios']['rows']] == ['fee_x3', 'slippage_x10']
    assert 'private-marker' not in r.text and db.read_bytes() == before


@pytest.mark.parametrize('name', ['fee_x3/private', 'fee_xnan', 'fee_x-1', 'slippage_x3_private'])
def test_custom_scenario_name_rejects_nonpublic(ctx, name):
    client, db, _, _, _ = ctx
    scenario, _ = samples(ctx)
    scenario['scenarios'][0]['name'] = name
    insert(ctx, 'scenarios', scenario, details={'accept_caution_opt_in': True})
    before = db.read_bytes()
    r = client.get(URL)
    assert r.status_code == 409 and name not in r.text and db.read_bytes() == before


def test_inconclusive_latency_receipt_with_rejected_gate(ctx):
    client, db, _, _, _ = ctx
    _, latency = samples(ctx)
    latency['cells'][0]['total_pnl'] = -5
    latency['verdict'] = {'judged_tier_ms': None, 'passes_latency_gate': None, 'inconclusive': True}
    insert(ctx, 'latency', latency, verdict='FAIL')
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_transitions SET to_state='CANDIDATE_REJECTED'")
    before = db.read_bytes()
    r = client.get(URL)
    assert r.status_code == 200, r.text
    result = r.json()['latency']
    assert result['gate_verdict'] == 'FAIL' and result['receipt_passed'] is None
    assert result['judged_tier_ms'] is None and result['cells'][0]['total_pnl'] == -5
    assert len(result['cells']) == 3 and 'private-marker' not in r.text and db.read_bytes() == before


@pytest.mark.parametrize('verdict', [
    {'judged_tier_ms': None, 'inconclusive': True},
    {'judged_tier_ms': None, 'passes_latency_gate': None},
    {'judged_tier_ms': None, 'passes_latency_gate': None, 'inconclusive': False},
    {'judged_tier_ms': None, 'passes_latency_gate': 'null', 'inconclusive': True},
    {'judged_tier_ms': 80, 'passes_latency_gate': True, 'inconclusive': True},
])
def test_malformed_latency_receipt_is_refused(ctx, verdict):
    client, db, _, _, _ = ctx
    _, latency = samples(ctx)
    latency['verdict'] = verdict
    insert(ctx, 'latency', latency, verdict='FAIL')
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_transitions SET to_state='CANDIDATE_REJECTED'")
    before = db.read_bytes()
    r = client.get(URL)
    assert r.status_code == 409 and 'private-marker' not in r.text and db.read_bytes() == before


@pytest.mark.parametrize('gate', ['scenarios', 'latency'])
def test_unlinked_inconclusive_is_unavailable_without_artifact_read(ctx, gate, monkeypatch):
    from pathlib import Path
    client, db, _, _, _ = ctx
    scenario, latency = samples(ctx)
    path = insert(ctx, gate, scenario if gate == 'scenarios' else latency, verdict='INCONCLUSIVE')
    with sqlite3.connect(db) as con:
        con.execute('DELETE FROM campaign_transitions')
    real_read = Path.read_bytes
    def tracked(p):
        assert p != path, 'unlinked receipt was opened'
        return real_read(p)
    monkeypatch.setattr(Path, 'read_bytes', tracked)
    before = db.read_bytes()
    r = client.get(URL)
    assert r.status_code == 200 and r.json()[gate] is None
    assert 'private-marker' not in r.text and db.read_bytes() == before


@pytest.mark.parametrize('gate,verdict', [('scenarios', 'PASS'), ('scenarios', 'FAIL'), ('latency', 'PASS'), ('latency', 'FAIL')])
def test_unlinked_decisive_result_remains_integrity_error(ctx, gate, verdict):
    client, db, _, _, _ = ctx
    scenario, latency = samples(ctx)
    insert(ctx, gate, scenario if gate == 'scenarios' else latency, verdict=verdict)
    with sqlite3.connect(db) as con:
        con.execute('DELETE FROM campaign_transitions')
    before = db.read_bytes()
    r = client.get(URL)
    assert r.status_code == 409 and 'private-marker' not in r.text and db.read_bytes() == before
