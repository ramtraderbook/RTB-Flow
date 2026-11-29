import json
import sqlite3

import pytest

from backend_nautilus.tests.test_campaign_performance import setup, artifact, gate

REPORT = '/api/campaigns/camp1/candidates/cand1/report'
BASE = '/api/campaigns/camp1/candidates/cand1/'


def panel(client, name):
    response = client.get(REPORT)
    assert response.status_code == 200
    return next(x['details'] for x in response.json()['stages'] if x['gate_id'] == name)


def test_sensitivity_real_diagnostic_keys(setup):
    client, db, tmp = setup
    criteria = {'dsr': {'status': 'PASS', 'value': 0.9}, 'bootstrap_pnl_ci_low': {'status': 'DIAGNOSTIC', 'value': 12.5}, 'mc_p_value': {'status': 'DIAGNOSTIC', 'value': 0.04}}
    gate(db, 'sensitivity', artifact(tmp / 'sens.json', {}), {'criteria': criteria})
    # Avoid unrelated artifact verification; the gate details are the evidence under test.
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_gate_results SET artifact_path=NULL, artifact_sha256=NULL WHERE gate_id='sensitivity'")
    assert panel(client, 'sensitivity')['criteria'] == criteria


def test_parameter_condition_axes(setup):
    client, db, _ = setup
    axes = {'required_conditions.0.value': {'step': 2, 'n_steps': 1, 'min': 1, 'max': 4}, 'optional_conditions.2.value': {'step': 1, 'n_steps': 2}}
    with sqlite3.connect(db) as con:
        con.execute('UPDATE campaign_candidates SET params_json=? WHERE candidate_id=?', (json.dumps({'oat': {'parameters': axes}}), 'cand1'))
    r = client.get(BASE + 'run-report')
    assert r.status_code == 200
    assert json.loads(r.json()['inferred_parameters_json'])['oat']['parameters'] == axes


def test_safe_stage_diagnostics(setup):
    client, db, tmp = setup
    gate(db, 'static_validation', artifact(tmp / 'static.json', {}), {'errors': ['R01: /private/text', 'R02: secret']})
    gate(db, 'semantic_verification', artifact(tmp / 'semantic.json', {}), {'examples': [{'matched': True}, {'matched': False}]})
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_gate_results SET verdict='FAIL' WHERE gate_id IN ('static_validation','semantic_verification')")
    r = client.get(REPORT)
    assert r.status_code == 200
    stages = {x['gate_id']: x['details'] for x in r.json()['stages']}
    assert stages['static_validation']['error_count'] == 2
    assert stages['static_validation']['error_codes'] == ['R01', 'R02']
    assert stages['semantic_verification']['matched_count'] == 1
    assert '/private' not in r.text and 'secret' not in r.text


def test_nested_scenarios_and_testnet_counts(setup):
    client, db, tmp = setup
    gate(db, 'approved_for_paper', artifact(tmp / 'approval.json', {}), {'scenarios': {'verdict': 'FAIL', 'details': {'best_verdict': 'CAUTION', 'bound_fresh_verdicts': ['CAUTION', 'REJECT', '/private']}}})
    gate(db, 'testnet', artifact(tmp / 'testnet.json', {}), {'session_ids': ['private-id-1', 'private-id-2']})
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_gate_results SET verdict='ENGINE_ERROR' WHERE gate_id IN ('approved_for_paper','testnet')")
    r = client.get(REPORT)
    assert r.status_code == 200
    stages = {x['gate_id']: x['details'] for x in r.json()['stages']}
    assert stages['approved_for_paper']['scenarios']['details'] == {'best_verdict': 'CAUTION', 'bound_fresh_verdicts': ['CAUTION', 'REJECT']}
    assert stages['testnet']['session_count'] == 2
    assert '/private' not in r.text and 'private-id' not in r.text


def test_deep_parameters_never_raise(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as con:
        con.execute('UPDATE campaign_candidates SET params_json=? WHERE candidate_id=?', ('{"x":' * 10000 + '0' + '}' * 10000, 'cand1'))
    r = client.get(BASE + 'run-report')
    assert r.status_code == 409 or (r.status_code == 200 and r.json()['inferred_parameters_json'] is None)


def test_transition_safe_actor(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,actor,ts_ms) VALUES ('camp1','cand1','IDEA','GENERATED','operator.name@example',0)")
    r = client.get(BASE + 'transitions')
    assert r.status_code == 200
    assert r.json()[-1]['actor'] == 'operator.name@example'


@pytest.mark.parametrize('actor', ['gate:replay', 'gate:paper', 'gate:approved_for_paper', 'driver'])
def test_transition_keeps_canonical_automated_actors(setup, actor):
    client, db, _ = setup
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,actor,ts_ms) VALUES ('camp1','cand1','IDEA','GENERATED',?,0)", (actor,))
    r = client.get(BASE + 'transitions')
    assert r.status_code == 200
    assert r.json()[-1]['actor'] == actor


@pytest.mark.parametrize('actor', ['gate:C:/private', 'gate:', 'gate:replay/../x', 'gate:not_a_campaign_gate'])
def test_transition_refuses_malformed_gate_actor(setup, actor):
    client, db, _ = setup
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,actor,ts_ms) VALUES ('camp1','cand1','IDEA','GENERATED',?,0)", (actor,))
    r = client.get(BASE + 'transitions')
    assert r.status_code == 200 and r.json()[-1]['actor'] is None


def test_canonical_bracketed_static_errors_keep_rule_codes(setup):
    client, db, tmp = setup
    ref = artifact(tmp / 'static.json', {})
    gate(db, 'static_validation', ref, {'errors': ['[ERROR][R01] required condition missing', '[ERROR][RA01] bad archetype', 'free text C:/private']})
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_gate_results SET verdict='FAIL' WHERE gate_id='static_validation'")
    details = panel(client, 'static_validation')
    assert details['error_count'] == 3
    assert details['error_codes'] == ['R01', 'RA01']
    assert 'C:/private' not in json.dumps(details)


def test_report_refuses_changed_replay_metrics(setup):
    from backend_nautilus.tests.test_campaign_performance import metrics
    client, db, tmp = setup
    ref = metrics(tmp)
    gate(db, 'replay', ref, {})
    with open(ref['path'], 'ab') as fh:
        fh.write(b' ')
    assert client.get(REPORT).status_code == 409
