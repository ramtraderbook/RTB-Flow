"""Regression coverage for campaign public OOS privacy."""
import json
import sqlite3

import pytest

from backend_nautilus.tests.test_campaign_performance import setup, artifact, gate, metrics, response

REPORT = '/api/campaigns/camp1/candidates/cand1/report'


def test_spawned_oos_failure_persists_fixed_reason(tmp_path, monkeypatch, caplog):
    from fastapi.testclient import TestClient
    from backend_nautilus.api import campaign_routes
    from backend_nautilus.tests import test_campaign_driver as d
    from backend_nautilus.tests.test_campaign_routes import _make_test_app

    db, store = d._make_store(tmp_path)
    try:
        d._seed_campaign(db, 'camp1')
        d._seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
        d._seed_dual_replay_proof(store, tmp_path)
        d._seed_dual_wfo_proof(store, tmp_path)
        store.compare_and_swap_transition(campaign_id='camp1', candidate_id='cand1', from_state='WFO_PASSED', to_state='LATENCY_PASSED', ts_ms=0, actor='fixture', reason='Synthetic prerequisite')
        gid = gate(db, 'latency', artifact(tmp_path / 'latency.json', {}), {'age_days': 0})
        with sqlite3.connect(db) as con:
            con.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,actor,ts_ms,gate_result_id) VALUES ('camp1','cand1','SCENARIOS_PASSED','LATENCY_PASSED','driver',0,?)", (gid,))
        secret = str(tmp_path / '2026-05-01_2026-05-31' / 'output')
        jobs = d._FakeJobManager([lambda: (None, 'error', 'failure ' + secret)])
        driver = d._make_driver(store, tmp_path, job_manager=jobs)
        result = d._run(driver.advance(now_ms=d._NOW_MS, stage_inputs=d.StageInputs()))
        assert result.verdict.value == 'ENGINE_ERROR'
        with sqlite3.connect(db) as con:
            persisted = con.execute("SELECT details_json FROM campaign_gate_results WHERE gate_id='oos'").fetchone()[0]
        assert secret not in json.loads(persisted)['reason']
        assert json.loads(persisted)['reason'] == 'OOS run failed'
        assert secret in caplog.text
        monkeypatch.setattr(campaign_routes, '_DB_PATH', db)
        with TestClient(_make_test_app()) as client:
            r = client.get(REPORT)
        assert r.status_code == 200 and secret not in r.text
    finally:
        store.close()


def test_run_report_projects_approved_parameters_without_hostile_fields(setup):
    from backend_nautilus.campaign.authoring import compute_params_sha256
    client, db, _ = setup
    params = {'optimization': {'parameters': {'stop_loss': {'step': 0.5, 'n_steps': 2, 'min': 1, 'max': 3},
                                              '/private/axis': {'step': 1, 'n_steps': 1}},
                               'shortlist_k': 2, 'max_points': 50},
              'oat': {'parameters': {'cooldown_seconds': {'step': 2, 'n_steps': 1}},
                      'criterion': 'retention-v1'},
              '/private/key': '2026-05-01'}
    raw = json.dumps(params, sort_keys=True)
    with sqlite3.connect(db) as con:
        con.execute('UPDATE campaign_candidates SET params_json=?, approved_params_sha256=?, owner_approval_ts_ms=1 WHERE candidate_id=?',
                    (raw, compute_params_sha256(raw), 'cand1'))
    r = client.get('/api/campaigns/camp1/candidates/cand1/run-report')
    assert r.status_code == 200 and r.json()['inferred_parameters_approved'] is True
    projected = json.loads(r.json()['inferred_parameters_json'])
    assert projected['optimization']['parameters']['stop_loss'] == {'step': 0.5, 'n_steps': 2, 'min': 1, 'max': 3}
    assert projected['oat']['parameters']['cooldown_seconds']['step'] == 2
    assert projected['oat']['criterion'] == 'retention-v1'
    assert '/private' not in r.text and '2026-05-01' not in r.text


@pytest.mark.parametrize('threshold', [0.5, {'min': 1, 'max': 10, 'step': 1}])
def test_run_report_preserves_approved_legacy_threshold(setup, threshold):
    from backend_nautilus.campaign.authoring import compute_params_sha256
    client, db, _ = setup
    params = {'threshold': threshold, '/private/key': '/private/value'}
    raw = json.dumps(params, sort_keys=True)
    with sqlite3.connect(db) as con:
        con.execute('UPDATE campaign_candidates SET params_json=?, approved_params_sha256=?, owner_approval_ts_ms=1 WHERE candidate_id=?',
                    (raw, compute_params_sha256(raw), 'cand1'))
    r = client.get('/api/campaigns/camp1/candidates/cand1/run-report')
    assert r.status_code == 200 and r.json()['inferred_parameters_approved'] is True
    assert json.loads(r.json()['inferred_parameters_json']) == {'threshold': threshold}
    assert '/private' not in r.text
    with sqlite3.connect(db) as con:
        assert con.execute('SELECT params_json FROM campaign_candidates WHERE candidate_id=?', ('cand1',)).fetchone()[0] == raw


def test_legacy_threshold_drops_untyped_and_unknown_values(setup):
    client, db, _ = setup
    raw = json.dumps({'threshold': {'min': 1, 'max': '/private/value', 'step': True, '/private/key': 2}})
    with sqlite3.connect(db) as con:
        con.execute('UPDATE campaign_candidates SET params_json=? WHERE candidate_id=?', (raw, 'cand1'))
    r = client.get('/api/campaigns/camp1/candidates/cand1/run-report')
    assert r.status_code == 200
    assert json.loads(r.json()['inferred_parameters_json']) == {'threshold': {'min': 1}}
    assert '/private' not in r.text


def test_run_report_rejects_untrusted_digest_projection(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_candidates SET yaml_sha256='/private/2026-05-01' WHERE candidate_id='cand1'")
    r = client.get('/api/campaigns/camp1/candidates/cand1/run-report')
    assert r.status_code == 200 and r.json()['minted_yaml_sha256'] is None
    assert '/private' not in r.text


def test_candidate_list_hides_untrusted_yaml_digest(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_candidates SET yaml_sha256='/private/secret' WHERE candidate_id='cand1'")
    r = client.get('/api/campaigns/camp1/candidates')
    assert r.status_code == 200
    assert r.json()[0]['yaml_sha256'] is None
    assert '/private' not in r.text


def test_run_report_does_not_approve_changed_parameters(setup):
    from backend_nautilus.campaign.authoring import compute_params_sha256
    client, db, _ = setup
    approved = json.dumps({'threshold': 1})
    with sqlite3.connect(db) as con:
        con.execute('UPDATE campaign_candidates SET params_json=?, approved_params_sha256=?, owner_approval_ts_ms=1 WHERE candidate_id=?',
                    (json.dumps({'threshold': 2}), compute_params_sha256(approved), 'cand1'))
    r = client.get('/api/campaigns/camp1/candidates/cand1/run-report')
    assert r.status_code == 200
    assert r.json()['inferred_parameters_approved'] is False


def test_cribado_conflict_exposes_only_trusted_gate_id(setup, monkeypatch):
    from backend_nautilus.api import campaign_routes
    from backend_nautilus.campaign.errors import ReportIntegrityError
    client, _, _ = setup
    def fail(*args, **kwargs):
        raise ReportIntegrityError("gate_id='cribado' /private/2026-05-01")
    monkeypatch.setattr(campaign_routes.reporting, 'build_candidate_status_report', fail)
    r = client.get(REPORT)
    assert r.status_code == 409
    assert r.json()['detail'] == 'Campaign evidence integrity check failed'
    assert '/private' not in r.text and '2026-05-01' not in r.text


def test_report_smoke_projects_only_typed_known_evidence(setup):
    client, db, tmp = setup
    ref = artifact(tmp / 'smoke.json', {'total_trades': 2})
    details = {'total_trades': 2, 'gate_status': 'passed', 'validation_status': 'VALIDATED',
               'loaded_ok': True, 'has_evaluation_evidence': True,
               'unknown_field': '/private/diagnostic', 'extra': {'total_trades': 999, 'path': '/private/nested'},
               'reason': '/private/reason', 'diagnostic': 'plain private text',
               'criteria': {'dsr': {'value': 999}}, 'total_pnl': 987}
    gate(db, 'smoke', ref, details)
    r = client.get(REPORT)
    assert r.status_code == 200
    panel = next(s for s in r.json()['stages'] if s['gate_id'] == 'smoke')
    assert panel['artifact_sha256'] == ref['sha256']
    assert panel['details'] == {'total_trades': 2, 'gate_status': 'passed', 'validation_status': 'VALIDATED',
                                'loaded_ok': True, 'has_evaluation_evidence': True,
                                'reason': 'Motivo registrado no público (ver logs)'}
    assert '/private' not in r.text and 'unknown_field' not in r.text and 'diagnostic' not in r.text
    with sqlite3.connect(db) as con:
        assert json.loads(con.execute("SELECT details_json FROM campaign_gate_results WHERE gate_id='smoke'").fetchone()[0]) == details


@pytest.mark.parametrize('receipt', ['ROBUST', 'CAUTION', 'REJECT', 'INCONCLUSIVE'])
def test_scenario_receipt_enum_excludes_untrusted_values(setup, receipt):
    client, db, tmp = setup
    gid = gate(db, 'scenarios', artifact(tmp / 'scenario.json', {}),
               {'best_verdict': receipt, 'bound_fresh_verdicts': [receipt, '/private/receipt']})
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_gate_results SET verdict='FAIL' WHERE id=?", (gid,))
    r = client.get(REPORT)
    assert r.status_code == 200
    details = next(s for s in r.json()['stages'] if s['gate_id'] == 'scenarios')['details']
    assert details['best_verdict'] == receipt and details['bound_fresh_verdicts'] == [receipt]
    assert '/private' not in r.text


def test_scenario_report_preserves_receipt_verdicts_without_mutation(setup):
    client, db, tmp = setup
    details = {'best_verdict': 'CAUTION', 'bound_fresh_verdicts': ['CAUTION', 'REJECT', 'INCONCLUSIVE'],
               'accept_caution_opt_in': False, 'message': '/private/diagnostic'}
    gid = gate(db, 'scenarios', artifact(tmp / 'scenario.json', {}), details)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_gate_results SET verdict='FAIL' WHERE id=?", (gid,))
    r = client.get(REPORT)
    assert r.status_code == 200
    panel = next(s for s in r.json()['stages'] if s['gate_id'] == 'scenarios')
    assert panel['verdict'] == 'FAIL' and panel['integrity_checked'] is True
    assert panel['details'] == {k: v for k, v in details.items() if k != 'message'}
    with sqlite3.connect(db) as con:
        assert json.loads(con.execute('SELECT details_json FROM campaign_gate_results WHERE id=?', (gid,)).fetchone()[0]) == details


@pytest.mark.parametrize('candidate_id', ['20260501', '2026-05-01'])
@pytest.mark.parametrize('endpoint', ['report', 'run-report', 'performance', 'transitions'])
def test_missing_candidate_errors_do_not_echo_reserved_token(setup, candidate_id, endpoint):
    client, _, _ = setup
    r = client.get('/api/campaigns/camp1/candidates/' + candidate_id + '/' + endpoint)
    assert r.status_code == 404
    assert r.json() == {'detail': 'candidate not found'}
    assert candidate_id not in r.text


def test_funnel_digests_are_publicly_typed_without_mutation(setup):
    from backend_nautilus.campaign.funnel import FunnelStore
    client, db, _ = setup
    FunnelStore(db)
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO campaign_funnels VALUES ('camp1','funnel-v1',2,'FROZEN',0,NULL,1)")
        con.execute("INSERT INTO campaign_funnel_members VALUES ('camp1',1,'cand1',1,1,?)", ('/private/receipt',))
        con.execute("INSERT INTO campaign_funnel_attempts VALUES ('camp1',1,'cand1',2,'FAIL',?,1)", ('a' * 64,))
        con.execute("INSERT INTO campaign_funnel_events VALUES ('camp1',2,'cand1',3,'REJECTED_DOWNSTREAM',?,2)", ('/private/event',))
    r = client.get('/api/campaigns/camp1/funnel')
    assert r.status_code == 200 and '/private' not in r.text
    assert r.json()['members'][0]['cribado_artifact_sha256'] is None
    assert [a['artifact_sha256'] for a in r.json()['attempts']] == ['a' * 64, None]
    with sqlite3.connect(db) as con:
        assert con.execute('SELECT cribado_artifact_sha256 FROM campaign_funnel_members').fetchone()[0] == '/private/receipt'
        assert con.execute('SELECT artifact_sha256 FROM campaign_funnel_events').fetchone()[0] == '/private/event'


def test_smoke_run_report_validates_status(setup):
    client, db, tmp = setup
    secret = str(tmp / '2026-05-01_2026-05-31')
    ref = artifact(tmp / 'smoke.json', {'total_trades': 2})
    gate(db, 'smoke', ref, {'total_trades': 2, 'gate_status': secret, 'validation_status': 'VALIDATED', 'loaded_ok': True})
    r = client.get('/api/campaigns/camp1/candidates/cand1/run-report')
    assert r.status_code == 200
    payload = r.json()['in_sample_metrics']
    assert payload['gate_status'] is None and payload['validation_status'] == 'VALIDATED'
    assert payload['total_trades'] == 2 and payload['loaded_ok'] is True
    assert secret not in r.text


@pytest.mark.parametrize('case', ['strategy', 'gate_status', 'max_ticks'])
def test_oos_gate_untrusted_fields_do_not_escape(tmp_path, monkeypatch, case):
    from fastapi.testclient import TestClient
    from backend_nautilus.api import campaign_routes
    from backend_nautilus.tests import test_campaign_driver as d
    from backend_nautilus.tests.test_campaign_routes import _make_test_app
    db, store = d._make_store(tmp_path)
    try:
        d._seed_campaign(db, 'camp1')
        d._seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
        d._seed_dual_replay_proof(store, tmp_path)
        d._seed_dual_wfo_proof(store, tmp_path)
        store.compare_and_swap_transition(campaign_id='camp1', candidate_id='cand1', from_state='WFO_PASSED', to_state='LATENCY_PASSED', ts_ms=0, actor='fixture', reason='Synthetic prerequisite')
        gid = gate(db, 'latency', artifact(tmp_path / 'latency.json', {}), {'age_days': 0})
        with sqlite3.connect(db) as con:
            con.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,actor,ts_ms,gate_result_id) VALUES ('camp1','cand1','SCENARIOS_PASSED','LATENCY_PASSED','driver',0,?)", (gid,))
        secret = str(tmp_path / '2026-05-01_2026-05-31')
        directory = tmp_path / 'oos'
        values = {'date_from': d._OOS_FROM, 'date_to': d._OOS_TO, 'result_class': 'VALIDATED', case: secret}
        if case == 'gate_status':
            values['result_class'] = 'COMPAT'
        d._write_metrics(directory, values)
        driver = d._make_driver(store, tmp_path, job_manager=d._FakeJobManager([]))
        result = d._run(driver.advance(now_ms=d._NOW_MS, stage_inputs=d.StageInputs(oos_results_dir=str(directory))))
        assert result.verdict.value == {'strategy': 'ENGINE_ERROR', 'gate_status': 'INCONCLUSIVE', 'max_ticks': 'PASS'}[case]
        monkeypatch.setattr(campaign_routes, '_DB_PATH', db)
        with TestClient(_make_test_app()) as client:
            r = client.get(REPORT)
        assert r.status_code == 200
        assert '2026-05-01' not in r.text and secret not in r.text
        panel = next(s for s in r.json()['stages'] if s['gate_id'] == 'oos')
        if case == 'max_ticks':
            assert 'max_ticks' not in panel['details']
    finally:
        store.close()


def test_wfo_missing_artifact_path_is_not_public(setup):
    client, db, tmp = setup
    secret = str(tmp / '2026-05-01_2026-05-31' / 'wfo.json')
    gid = gate(db, 'wfo', {'path': secret, 'sha256': None})
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_gate_results SET verdict='ENGINE_ERROR' WHERE id=?", (gid,))
    r = client.get(REPORT)
    assert r.status_code == 200
    panel = next(s for s in r.json()['stages'] if s['gate_id'] == 'wfo')
    assert panel['artifact_path'] is None and '2026-05-01' not in r.text


def test_redaction_helper_nested_keys_and_values():
    from backend_nautilus.campaign.public_redaction import redact_reserved
    payload = {'20260501': [{'nested': '2026-05-01 / 20260531 / 2026-05-31'}]}
    assert redact_reserved(payload, '2026-05-01', '2026-05-31') == {
        '[reservado]': [{'nested': '[reservado] / [reservado] / [reservado]'}]}
    assert '20260501' in payload


def test_redaction_failure_returns_409(setup, monkeypatch):
    from backend_nautilus.api import campaign_routes
    client, _, _ = setup
    def fail(*args):
        raise RuntimeError('secret')
    monkeypatch.setattr(campaign_routes, 'redact_reserved', fail)
    r = client.get(REPORT)
    assert r.status_code == 409
    assert r.json()['detail'] == 'public redaction failed'


def test_historical_oos_source_and_reason_are_not_public(setup):
    client, db, tmp = setup
    secret = str(tmp / '2026-05-01_2026-05-31' / 'metrics.json')
    gid = gate(db, 'oos', {'path': secret, 'sha256': 'a' * 64}, {
        'source_results_dir': str(tmp / '2026-05-01_2026-05-31'),
        'reason': 'metrics snapshot failed: ' + secret,
    })
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_gate_results SET verdict='ENGINE_ERROR' WHERE id=?", (gid,))
    r = client.get(REPORT)
    assert r.status_code == 200
    assert secret not in r.text and '2026-05-01' not in r.text


def test_replay_public_artifact_and_source_are_not_paths(setup):
    client, db, tmp = setup
    ref = metrics(tmp)
    gate(db, 'replay', ref, {'source_results_dir': str(tmp)})
    r = client.get(REPORT)
    assert r.status_code == 200
    replay = next(s for s in r.json()['stages'] if s['gate_id'] == 'replay')
    assert replay['artifact_path'] is None
    assert replay['artifact_sha256'] == ref['sha256']
    assert 'source_results_dir' not in replay['details']


def test_transition_reserved_dates_are_redacted(setup):
    client, db, tmp = setup
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,reason) VALUES ('camp1','cand1','IDEA','GENERATED',0,'test',?)", ('reserved 2026-05-01 and 20260531',))
    r = client.get('/api/campaigns/camp1/candidates/cand1/transitions')
    assert r.status_code == 200
    assert r.json()[0]['reason'] == 'Motivo registrado no público'


@pytest.mark.parametrize('endpoint,module,function', [
    ('report', 'reporting', 'build_candidate_status_report'),
    ('performance', 'performance', 'build_performance'),
])
def test_integrity_error_never_exposes_untrusted_values(setup, monkeypatch, endpoint, module, function):
    from backend_nautilus.api import campaign_routes
    from backend_nautilus.campaign.errors import ReportIntegrityError
    client, _, _ = setup
    def fail(*args, **kwargs):
        raise ReportIntegrityError('bad verdict /private/2026-05-01.json')
    monkeypatch.setattr(getattr(campaign_routes, module), function, fail)
    r = client.get('/api/campaigns/camp1/candidates/cand1/' + endpoint)
    assert r.status_code == 409
    assert r.json()['detail'] == 'Campaign evidence integrity check failed'


def test_transition_known_actor_and_reason_are_preserved(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,reason) VALUES ('camp1','cand1','IDEA','GENERATED',0,'owner','terminal rejected')")
    r = client.get('/api/campaigns/camp1/candidates/cand1/transitions')
    assert r.status_code == 200
    assert r.json()[0]['actor'] == 'owner' and r.json()[0]['reason'] == 'terminal rejected'


def test_transition_paths_are_not_public(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,reason) VALUES ('camp1','cand1','IDEA','GENERATED',0,?,?)", ('/private/actor', '/private/receipt.json'))
    r = client.get('/api/campaigns/camp1/candidates/cand1/transitions')
    assert r.status_code == 200 and '/private' not in r.text


def test_funnel_redacts_reserved_dates_and_refuses_orphan(setup):
    from backend_nautilus.campaign.funnel import FunnelStore
    client, db, _ = setup
    store = FunnelStore(db)
    store.open_funnel('camp1')
    store.discard('camp1', 'cand1', 'reserved 2026-05-01 and 20260531', 1)
    r = client.get('/api/campaigns/camp1/funnel')
    assert r.status_code == 200
    assert r.json()['discards'][0]['reason'] == 'Motivo registrado no público'
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO campaign_funnels VALUES ('orphan','funnel-v1',2,'OPEN',NULL,NULL,1)")
    assert client.get('/api/campaigns/orphan/funnel').status_code == 409


def test_performance_unknown_labels_are_other(setup, monkeypatch):
    client, db, tmp = setup
    ref = artifact(tmp / 'metrics.json', {
        'strategy_yaml_sha256': 'a' * 64, 'date_from': '2026-01-01',
        'date_to': '2026-04-30', 'execution_mode': 'nautilus_trade_fill',
        'result_class': 'VALIDATED', 'exit_model': '2026-05-01',
        'by_exit_reason': {'2026-05-01': {'total_pnl': 2}},
    })
    import hashlib
    from backend_nautilus.api import campaign_actions
    monkeypatch.setattr(campaign_actions, '_RESULTS_ROOT', tmp)
    root = tmp / '.campaign_snapshots'
    root.mkdir()
    data = json.dumps([{'exit_reason': '2026-05-01'}]).encode()
    digest = hashlib.sha256(data).hexdigest()
    path = root / (digest + '.json')
    path.write_bytes(data)
    trades = {'path': str(path), 'sha256': digest}
    gate(db, 'replay', ref, {'companion_artifacts': {'trades': trades}})
    r = response(client)
    assert r.status_code == 200
    replay = r.json()['replay']
    assert replay['execution']['exit_model'] == 'other'
    assert 'other' in replay['breakdowns']['by_exit_reason']
    assert replay['trades']['rows'][0]['exit_reason'] == 'other'
