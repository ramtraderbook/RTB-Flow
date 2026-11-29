"""Regression coverage for campaign public OOS privacy."""
import json
import sqlite3

import pytest

from backend_nautilus.tests.test_campaign_performance import setup, artifact, gate, metrics, response

REPORT = '/api/campaigns/camp1/candidates/cand1/report'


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
    assert r.json()[0]['reason'] == 'reserved [reservado] and [reservado]'


def test_performance_unknown_labels_are_other(setup):
    client, db, tmp = setup
    ref = artifact(tmp / 'metrics.json', {
        'strategy_yaml_sha256': 'a' * 64, 'date_from': '2026-01-01',
        'date_to': '2026-04-30', 'execution_mode': 'nautilus_trade_fill',
        'result_class': 'VALIDATED', 'exit_model': '2026-05-01',
        'by_exit_reason': {'2026-05-01': {'total_pnl': 2}},
    })
    trades = artifact(tmp / 'trades.json', [{'exit_reason': '2026-05-01'}])
    gate(db, 'replay', ref, {'companion_artifacts': {'trades': trades}})
    r = response(client)
    assert r.status_code == 200
    replay = r.json()['replay']
    assert replay['execution']['exit_model'] == 'other'
    assert 'other' in replay['breakdowns']['by_exit_reason']
    assert replay['trades']['rows'][0]['exit_reason'] == 'other'
