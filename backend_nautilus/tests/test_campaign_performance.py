"""Public performance and paged-results contracts, using isolated SQLite and artifacts."""
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from backend_nautilus.tests.test_campaign_routes import _make_test_app, _seed_campaign, _seed_candidate_at
from backend_nautilus.campaign.store import CampaignStore


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_routes
    db = str(tmp_path / 'campaign.db')
    monkeypatch.setattr(campaign_routes, '_DB_PATH', db)
    monkeypatch.setattr('backend_nautilus.api.campaign_actions._RESULTS_ROOT', tmp_path)
    store = CampaignStore(db)
    store.ensure_schema()
    store.close()
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CANDIDATE_REJECTED')
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_candidates SET yaml_sha256=? WHERE candidate_id='cand1'", ('a' * 64,))
    with TestClient(_make_test_app()) as client:
        yield client, db, tmp_path


def artifact(path, value):
    data = json.dumps(value).encode()
    path.write_bytes(data)
    return {'path': str(path), 'sha256': hashlib.sha256(data).hexdigest()}


def gate(db, kind, ref, details=None, *, bind_oos=False):
    defaults = {'result_class': 'VALIDATED'} if kind in ('replay', 'oos') else {'wfo_verdict': 'PASS'} if kind == 'wfo' else {}
    details = {**defaults, **(details or {})}
    # Model the driver's content-addressed writer for synthetic companions.
    if isinstance(details.get('companion_artifacts'), dict):
        from backend_nautilus.api import campaign_actions
        snapshot_dir = campaign_actions._RESULTS_ROOT / '.campaign_snapshots'
        snapshot_dir.mkdir(exist_ok=True, parents=True)
        refs = {}
        for name, item in details['companion_artifacts'].items():
            source = Path(item['path'])
            target = snapshot_dir / (item['sha256'] + '.json')
            target.write_bytes(source.read_bytes())
            refs[name] = {**item, 'path': str(target)}
        details['companion_artifacts'] = refs
        details.setdefault('companion_binding', {'candidate_id': 'cand1', 'gate_id': kind,
                           'metrics_sha256': ref['sha256'],
                           'digests': {name: item['sha256'] for name, item in refs.items()}})
    with sqlite3.connect(db) as con:
        cur = con.execute("INSERT INTO campaign_gate_results (campaign_id,candidate_id,gate_id,verdict,artifact_path,artifact_sha256,details_json,produced_at_ms) VALUES ('camp1','cand1',?,'PASS',?,?,?,0)", (kind, ref['path'], ref['sha256'], json.dumps(details)))
        if bind_oos:
            con.execute('INSERT INTO campaign_oos_looks VALUES (?, ?, ?, ?, ?, ?)', ('camp1', 'cand1', 'a' * 64, 0, 'PASS', cur.lastrowid))
        return cur.lastrowid


def response(client):
    return client.get('/api/campaigns/camp1/candidates/cand1/performance')


def metrics(tmp, **overrides):
    return artifact(tmp / 'metrics.json', {'strategy_yaml_sha256': 'a' * 64, 'date_from': '2026-01-01', 'date_to': '2026-04-30', 'execution_mode': 'nautilus_trade_fill', 'result_class': 'VALIDATED', 'total_trades': 4, 'total_pnl': 123, 'profit_factor': float('inf'), 'win_rate': True, **overrides})


def test_snapshot_caps_whitelist_and_summary(setup):
    client, db, tmp = setup
    ref = metrics(tmp, total_trades=550, total_pnl=sum(range(550)))
    equity = artifact(tmp / 'equity.json', [{'timestamp': 1767225600000 + i * 1000, 'equity': i} for i in range(2001)])
    trades = artifact(tmp / 'trades.json', [{'entry_time': 1767225600000 + i * 1000, 'pnl_net': i} for i in range(550)])
    gate(db, 'replay', ref, {'companion_artifacts': {'equity': equity, 'trades': trades}})
    r = response(client)
    assert r.status_code == 200
    replay = r.json()['replay']
    assert replay['equity']['status'] == 'digest_verified'
    points = replay['equity']['points']
    assert len(points) <= 1500 and points[0]['equity'] == 0 and points[-1]['equity'] == 2000
    assert replay['trades']['status'] == 'digest_verified' and replay['trades']['total'] == 550
    assert len(replay['trades']['rows']) == 500
    assert replay['metrics']['total_pnl'] == sum(range(550))
    assert 'profit_factor' not in replay['metrics'] and 'win_rate' not in replay['metrics']
    page = client.get('/api/campaigns/results/page').json()
    item = next(i for i in page['items'] if i['kind'] == 'candidate_result')
    assert item['summary']['total_pnl'] == sum(range(550)) and item['summary']['stages']['replay'] == 'PASS'
    (tmp / 'metrics.json').write_text('{}')
    item = next(i for i in client.get('/api/campaigns/results/page').json()['items'] if i['kind'] == 'candidate_result')
    assert item['summary'] is None and item['summary_error'] == 'integrity'


def test_trades_and_equity_are_time_ordered_before_capping(setup):
    client, db, tmp = setup
    ref = metrics(tmp, total_trades=600, total_pnl=sum(range(600)))
    base = 1767225600000
    # Stored out of order: newest trades first; equity points shuffled.
    rows = [{'entry_time': base + i * 1000, 'exit_time': base + i * 1000 + 500, 'pnl_net': i} for i in reversed(range(600))]
    trades = artifact(tmp / 'trades.json', rows)
    equity = artifact(tmp / 'equity.json', [{'timestamp': base + i, 'equity': i} for i in (2, 0, 1)])
    gate(db, 'replay', ref, {'companion_artifacts': {'equity': equity, 'trades': trades}})
    replay = response(client).json()['replay']
    kept = [row['pnl_net'] for row in replay['trades']['rows']]
    assert replay['trades']['total'] == 600
    assert kept == list(range(100, 600))  # the 500 most recent, chronological
    assert [p['equity'] for p in replay['equity']['points']] == [0, 1, 2]


def test_legacy_source_bound_and_unavailable(setup, monkeypatch):
    client, db, tmp = setup
    monkeypatch.setattr('backend_nautilus.api.campaign_actions._RESULTS_ROOT', tmp)
    ref = metrics(tmp)
    artifact(tmp / 'equity.json', [{'timestamp': 1767225600000, 'equity': 10}])
    gate(db, 'replay', ref, {'source_results_dir': str(tmp)})
    r = response(client)
    assert r.status_code == 200
    replay = r.json()['replay']
    assert replay['equity']['status'] == 'source_bound'
    assert replay['trades']['status'] == 'unavailable' and replay['trades']['rows'] == []


def test_companion_hash_mismatch_is_409(setup):
    client, db, tmp = setup
    ref = metrics(tmp)
    companion = artifact(tmp / 'equity.json', [])
    gate(db, 'replay', ref, {'companion_artifacts': {'equity': companion}})
    (tmp / '.campaign_snapshots' / (companion['sha256'] + '.json')).write_text('[1]')
    assert response(client).status_code == 409


def test_oos_never_exposes_dates_or_series(setup):
    client, db, tmp = setup
    ref = artifact(tmp / 'oos.json', {'strategy_yaml_sha256': 'a' * 64, 'date_from': '2026-05-01', 'date_to': '2026-05-31', 'execution_mode': 'nautilus_trade_fill', 'total_pnl': 2, 'trades': [1], 'equity': [2]})
    gate(db, 'oos', ref, bind_oos=True)
    r = response(client)
    assert r.status_code == 200
    oos = r.json()['oos']
    assert oos['metrics'] == {'total_pnl': 2}
    assert not any(k in json.dumps(oos) for k in ('date_from', 'date_to', 'trades', 'equity'))


def test_wfo_fold_scoreability_is_public(setup):
    client, db, tmp = setup
    wfo = artifact(tmp / 'wfo.json', {'strategy_yaml_sha256': 'a' * 64, 'verdict': 'PASS', 'folds': [
        {'fold_id': 1, 'decay_scoreable': False, 'decay_pct': 0.0},
        {'fold_id': 2, 'decay_scoreable': True, 'decay_pct': 0.5},
    ]})
    gate(db, 'wfo', wfo)
    r = response(client)
    assert r.status_code == 200
    assert [fold['decay_scoreable'] for fold in r.json()['wfo']['folds']] == [False, True]


def test_wfo_and_iso_timestamp_mapping(setup):
    client, db, tmp = setup
    ref = metrics(tmp, total_trades=1, total_pnl=0)
    equity = artifact(tmp / 'equity.json', [{'timestamp': '2026-01-01T00:00:00Z', 'equity': 5}])
    trades = artifact(tmp / 'trades.json', [{'entry_time': '2026-01-01T00:00:00Z', 'exit_time': 1767225600000000000, 'entry_side': 'BUY', 'entry_quantity': 0.1, 'duration_seconds': 12, 'pnl_net': 0}])
    gate(db, 'replay', ref, {'companion_artifacts': {'equity': equity, 'trades': trades}})
    wfo = artifact(tmp / 'wfo.json', {'strategy_yaml_sha256': 'a' * 64, 'verdict': 'PASS', 'folds': [{'fold_id': 1, 'decay_pct': 0.5, 'is_metrics': {'total_pnl': 8, 'bool': True}, 'oos_metrics': {'total_pnl': 2}, 'oos_window': ['2026-02-01', '2026-02-02']}]})
    gate(db, 'wfo', wfo)
    r = response(client)
    assert r.status_code == 200
    body = r.json()
    assert body['replay']['equity']['points'][0]['t'] == 1767225600000
    trade = body['replay']['trades']['rows'][0]
    assert trade['entry_time_ms'] == trade['exit_time_ms'] == 1767225600000
    assert trade['side'] == 'LONG' and trade['quantity'] == 0.1 and trade['duration_s'] == 12
    fold = body['wfo']['folds'][0]
    assert fold['is_metrics'] == {'total_pnl': 8} and 'oos_window' not in fold


@pytest.mark.parametrize('stage', ['replay', 'oos'])
def test_driver_companions_and_report(tmp_path, stage, monkeypatch):
    from backend_nautilus.tests import test_campaign_driver as d
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    db, store = d._make_store(tmp_path)
    d._seed_campaign(db, 'camp1')
    d._seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    if stage == 'oos':
        d._seed_dual_replay_proof(store, tmp_path)
        d._seed_dual_wfo_proof(store, tmp_path)
        store._conn.execute("UPDATE campaign_candidates SET state='LATENCY_PASSED' WHERE candidate_id='cand1'")
        store._conn.commit()
    directory = tmp_path / ('run' if stage == 'replay' else '2026-05-01_2026-05-31')
    d._write_metrics(directory, {'date_from': d._IS_FROM if stage == 'replay' else d._OOS_FROM, 'date_to': d._IS_TO if stage == 'replay' else d._OOS_TO, 'result_class': 'VALIDATED', 'exit_model': 'native_bracket'})
    (directory / 'equity.json').write_text('[]')
    (directory / 'trades.json').write_text('[]')
    jobs = d._legacy_replay_jobs(tmp_path) if stage == 'replay' else d._FakeJobManager([])
    driver = d._make_driver(store, tmp_path, job_manager=jobs)
    kwargs = {stage + '_results_dir': str(directory)}
    result = d._run(driver.advance(now_ms=d._NOW_MS, stage_inputs=d.StageInputs(**kwargs)))
    assert result.verdict.value == 'PASS'
    assert set(result.details['companion_artifacts']) == {'equity', 'trades'}
    if stage == 'oos':
        assert 'source_results_dir' not in result.details
        from backend_nautilus.api import campaign_routes
        monkeypatch.setattr(campaign_routes, '_DB_PATH', db)
        with TestClient(_make_test_app()) as client:
            public = client.get('/api/campaigns/camp1/candidates/cand1/report')
            assert public.status_code == 200
            assert '2026-05-01_2026-05-31' not in public.text
            assert 'source_results_dir' not in public.text
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert next(s for s in report.stages if s.gate_id == stage).verdict == 'PASS'
    store.close()


def test_replay_companion_snapshot_error_is_fail_closed(tmp_path, monkeypatch):
    """Replay evidence failure cannot advance or change the candidate state."""
    from backend_nautilus.tests import test_campaign_driver as d
    db, store = d._make_store(tmp_path)
    d._seed_campaign(db, 'camp1')
    d._seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    directory = tmp_path / 'run'
    d._write_metrics(directory, {'date_from': d._IS_FROM, 'date_to': d._IS_TO, 'result_class': 'VALIDATED', 'exit_model': 'native_bracket'})
    (directory / 'equity.json').write_text('[]')
    driver = d._make_driver(store, tmp_path, job_manager=d._legacy_replay_jobs(tmp_path))
    candidate_before = d._read_candidate(db, 'cand1')
    transitions_before = d._count_rows(db, 'campaign_transitions', candidate_id='cand1')
    original = driver._snapshot_artifact
    def snapshot(path):
        if path.endswith('equity.json'):
            raise OSError('simulated failure')
        return original(path)
    monkeypatch.setattr(driver, '_snapshot_artifact', snapshot)
    result = d._run(driver.advance(now_ms=d._NOW_MS, stage_inputs=d.StageInputs(replay_results_dir=str(directory))))
    assert result.verdict.value == 'ENGINE_ERROR'
    assert result.gate_id == 'replay'
    assert d._read_candidate(db, 'cand1') == candidate_before
    assert d._count_rows(db, 'campaign_transitions', candidate_id='cand1') == transitions_before
    store.close()


def test_replay_window_rejects_non_date_on_both_surfaces(setup):  # C2/C3
    client, db, tmp = setup
    ref = artifact(tmp / 'metrics.json', {
        'strategy_yaml_sha256': 'a' * 64,
        'date_from': '2026-01-01 (2026-05-01)',
        'date_to': '2026-04-30',
    })
    gate(db, 'replay', ref)
    assert response(client).status_code == 409
    r = client.get('/api/campaigns/results/page')
    assert r.status_code == 200
    row = next(i for i in r.json()['items'] if i['kind'] == 'candidate_result')
    assert (row['summary'], row['summary_error']) == (None, 'integrity')
    assert '2026-05-01' not in r.text


@pytest.mark.parametrize('folds', [None, [{'fold_id': '2026-05-01'}]])
def test_wfo_malformed_fold_fields_are_not_exposed(setup, folds):  # C2
    client, db, tmp = setup
    gate(db, 'wfo', artifact(tmp / 'wfo.json', {
        'strategy_yaml_sha256': 'a' * 64, 'verdict': 'PASS', 'folds': folds,
    }))
    r = response(client)
    if folds is None:
        assert r.status_code == 409
    else:
        assert r.status_code in (200, 409)
        assert '2026-05-01' not in r.text


def test_tampered_oos_companion_refuses_performance(setup):  # C2
    client, db, tmp = setup
    companion = tmp / 'equity.json'
    gate(db, 'oos', artifact(tmp / 'oos.json', {
        'strategy_yaml_sha256': 'a' * 64, 'execution_mode': 'nautilus_trade_fill', 'total_pnl': -9,
    }), {'companion_artifacts': {'equity': artifact(companion, [])}}, bind_oos=True)
    assert response(client).status_code == 200
    snapshot = tmp / '.campaign_snapshots' / (hashlib.sha256(b'[]').hexdigest() + '.json')
    snapshot.write_bytes(b'[1]')
    assert response(client).status_code == 409


@pytest.mark.parametrize('dates', [('2026-02-30', '2026-04-30'), ('2026-01-01', '2026-04-30X')])
def test_invalid_replay_dates_refuse_both_surfaces(setup, dates):
    client, db, tmp = setup
    gate(db, 'replay', artifact(tmp / 'metrics.json', {'strategy_yaml_sha256': 'a' * 64, 'date_from': dates[0], 'date_to': dates[1]}))
    assert response(client).status_code == 409
    row = next(i for i in client.get('/api/campaigns/results/page').json()['items'] if i['kind'] == 'candidate_result')
    assert row['summary'] is None and row['summary_error'] == 'integrity'


@pytest.mark.parametrize('folds', [{}, 'bad', [None]])
def test_wfo_invalid_fold_containers_refuse(setup, folds):
    client, db, tmp = setup
    gate(db, 'wfo', artifact(tmp / 'wfo.json', {'strategy_yaml_sha256': 'a' * 64, 'folds': folds}))
    assert response(client).status_code == 409


def test_wfo_summary_strings_and_fold_ids_are_restricted(setup):
    client, db, tmp = setup
    gate(db, 'wfo', artifact(tmp / 'wfo.json', {'strategy_yaml_sha256': 'a' * 64, 'verdict': '2026-05-01', 'fitness_metric': 'profit_2026-05-01', 'decay_metric': 'total_pnl_pct', 'dsr': '2026-05-01', 'folds': [{'fold_id': True}, {'fold_id': 17}, {'fold_id': 1.5}]}))
    r = response(client)
    assert r.status_code == 200 and '2026-05-01' not in r.text
    wfo = r.json()['wfo']
    assert wfo['summary'] == {'decay_metric': 'total_pnl_pct'}
    assert [f['fold_id'] for f in wfo['folds']] == [0, 17, 2]


def test_legacy_source_cannot_read_outside_results_root(setup, monkeypatch):  # C2
    from pathlib import Path

    client, db, tmp = setup
    root, outside = tmp / 'approved', tmp / 'outside'
    root.mkdir()
    outside.mkdir()
    ref = metrics(root)
    (outside / 'metrics.json').write_bytes(Path(ref['path']).read_bytes())
    artifact(outside / 'equity.json', [{'timestamp': 1767225600000, 'equity': 314}])
    gate(db, 'replay', ref, {'source_results_dir': str(root / '..' / 'outside')})
    monkeypatch.setattr('backend_nautilus.api.campaign_actions._RESULTS_ROOT', root)

    reads = []
    real_read = Path.read_bytes

    def track(path):
        if path.resolve().parent == outside:
            reads.append(path.name)
        return real_read(path)

    monkeypatch.setattr(Path, 'read_bytes', track)
    r = response(client)
    assert reads == []
    assert r.status_code in (200, 409)
    if r.status_code == 200:
        assert r.json()['replay']['equity']['status'] == 'unavailable'
        assert r.json()['replay']['equity']['points'] == []


def test_wfo_canonical_warning_verdict_is_kept(setup):  # C2 regression (allowlist)
    client, db, tmp = setup
    gate(db, 'wfo', artifact(tmp / 'wfo.json', {
        'strategy_yaml_sha256': 'a' * 64, 'verdict': 'WARNING',
        'fitness_metric': 'calmar_ratio', 'decay_metric': 'total_pnl_pct', 'folds': [],
    }), {'wfo_verdict': 'WARNING', 'accept_warning_opt_in': True})
    r = response(client)
    assert r.status_code == 200
    assert r.json()['wfo']['summary'] == {
        'wfo_verdict': 'WARNING', 'fitness_metric': 'calmar_ratio', 'decay_metric': 'total_pnl_pct',
    }


def test_unknown_oos_companion_key_is_rejected_without_echo(setup):  # C2 regression (leak)
    client, db, tmp = setup
    companion = artifact(tmp / 'equity.json', [])
    gate(db, 'oos', artifact(tmp / 'oos.json', {
        'strategy_yaml_sha256': 'a' * 64, 'execution_mode': 'nautilus_trade_fill', 'total_pnl': -9,
    }), {'companion_artifacts': {'2026-05-01': companion}}, bind_oos=True)
    r = response(client)
    assert r.status_code == 409
    assert '2026-05-01' not in r.text


def test_unconsumed_oos_is_not_published(setup):
    client, db, tmp = setup
    gate(db, 'oos', artifact(tmp / 'oos.json', {'strategy_yaml_sha256': 'a' * 64, 'total_pnl': 42}))
    assert response(client).json()['oos'] is None


def test_screening_replay_is_refused_on_both_surfaces(setup):
    client, db, tmp = setup
    ref = artifact(tmp / 'metrics.json', {'strategy_yaml_sha256': 'a' * 64, 'date_from': '2026-01-01', 'date_to': '2026-04-30', 'result_class': 'SCREENING', 'execution_mode': 'nautilus_trade_fill'})
    gate(db, 'replay', ref)
    assert response(client).status_code == 409
    item = next(i for i in client.get('/api/campaigns/results/page').json()['items'] if i['kind'] == 'candidate_result')
    assert item['summary'] is None and item['summary_error'] == 'integrity'


@pytest.mark.parametrize('name,row', [
    ('equity', {'timestamp': 1700000000000, 'equity': 7}),
    ('trades', {'entry_time': 1767225600000, 'exit_time': 1700000000000}),
])
def test_companion_outside_replay_window_refused(setup, name, row):
    client, db, tmp = setup
    ref = metrics(tmp)
    companion = artifact(tmp / (name + '.json'), [row])
    gate(db, 'replay', ref, {'companion_artifacts': {name: companion}})
    assert response(client).status_code == 409


def test_wfo_metric_keys_are_whitelisted(setup):
    client, db, tmp = setup
    ref = artifact(tmp / 'wfo.json', {'strategy_yaml_sha256': 'a' * 64, 'folds': [{'is_metrics': {'2026-05-01': 123, 'date_from': 1770000000, 'total_pnl': 7}, 'oos_metrics': {'2026-05-01': 123, 'total_pnl': 8}}]})
    gate(db, 'wfo', ref)
    r = response(client)
    assert r.status_code == 200
    fold = r.json()['wfo']['folds'][0]
    assert fold['is_metrics'] == {'total_pnl': 7}
    assert fold['oos_metrics'] == {'total_pnl': 8}
    assert '2026-05-01' not in r.text


@pytest.mark.parametrize('override', [
    {'result_class': 'SCREENING'}, {'cache_source': 'cache'},
    {'execution_mode': 'screening'},
])
def test_non_replay_provenance_refused_on_both_surfaces(setup, override):
    client, db, tmp = setup
    payload = {'strategy_yaml_sha256': 'a' * 64, 'date_from': '2026-01-01', 'date_to': '2026-04-30', 'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill', **override}
    gate(db, 'replay', artifact(tmp / 'metrics.json', payload))
    assert response(client).status_code == 409
    item = next(i for i in client.get('/api/campaigns/results/page').json()['items'] if i['kind'] == 'candidate_result')
    assert item['summary'] is None and item['summary_error'] == 'integrity'


def test_tampered_replay_verdict_refused_on_both_surfaces(setup):
    client, db, tmp = setup
    gate(db, 'replay', metrics(tmp), {'result_class': 'REJECTED'})
    assert response(client).status_code == 409
    item = next(i for i in client.get('/api/campaigns/results/page').json()['items'] if i['kind'] == 'candidate_result')
    assert item['summary'] is None and item['summary_error'] == 'integrity'


def test_oos_binding_required_and_consumed_result_published(setup):
    client, db, tmp = setup
    ref = artifact(tmp / 'oos.json', {'strategy_yaml_sha256': 'a' * 64, 'execution_mode': 'nautilus_trade_fill', 'result_class': 'VALIDATED', 'total_pnl': 7})
    gid = gate(db, 'oos', ref)
    assert response(client).json()['oos'] is None
    with sqlite3.connect(db) as con:
        con.execute('INSERT INTO campaign_oos_looks VALUES (?, ?, ?, ?, ?, ?)', ('camp1', 'cand1', 'a' * 64, 0, 'PASS', gid))
    r = response(client)
    assert r.status_code == 200
    assert r.json()['oos']['metrics'] == {'total_pnl': 7}
    with sqlite3.connect(db) as con:
        con.execute('UPDATE campaign_oos_looks SET gate_result_id=?', (gid + 1,))
    assert response(client).json()['oos'] is None


def test_oos_snapshot_failure_refuses_gate_result(tmp_path, monkeypatch):
    from backend_nautilus.tests import test_campaign_driver as d
    db, store = d._make_store(tmp_path)
    d._seed_campaign(db, 'camp1')
    d._seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    d._seed_dual_replay_proof(store, tmp_path)
    d._seed_dual_wfo_proof(store, tmp_path)
    store._conn.execute("UPDATE campaign_candidates SET state='LATENCY_PASSED' WHERE candidate_id='cand1'")
    store._conn.commit()
    directory = tmp_path / 'run'
    d._write_metrics(directory, {'date_from': d._OOS_FROM, 'date_to': d._OOS_TO, 'result_class': 'VALIDATED'})
    driver = d._make_driver(store, tmp_path, job_manager=d._FakeJobManager([]))
    def failure(path):
        raise OSError('snapshot failure')
    monkeypatch.setattr(driver, '_snapshot_artifact', failure)
    result = d._run(driver.advance(now_ms=d._NOW_MS, stage_inputs=d.StageInputs(oos_results_dir=str(directory))))
    assert result.verdict.value == 'ENGINE_ERROR'
    assert result.artifact_path is None and result.artifact_sha256 is None
    assert 'source_results_dir' not in result.details
    store.close()


@pytest.mark.parametrize('cache_source, fresh', [('none', True), (None, True), ('nautilus_native', False)])
def test_lane_honours_canonical_cache_source_literal(cache_source, fresh):  # JD-A-003 / real artifacts
    from backend_nautilus.campaign.errors import ReportIntegrityError
    from backend_nautilus.campaign.performance import _verify_lane
    payload = {'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill', 'cache_source': cache_source}
    if fresh:
        _verify_lane(payload)
    else:
        with pytest.raises(ReportIntegrityError):
            _verify_lane(payload)


@pytest.mark.parametrize('name,row,expected', [
    ('trades', {'entry_time': 1777593600000000000}, 409),
    ('trades', {'exit_time': 1777593600000000000}, 200),
    ('trades', {'exit_time': 1777593600000000001}, 409),
    ('equity', {'timestamp': '2026-05-01T00:00:00.000001Z', 'equity': 1}, 409),
])
def test_terminal_boundary_exactness(setup, name, row, expected):
    client, db, tmp = setup
    companion = artifact(tmp / (name + '.json'), [{**row, **({'pnl_net': 0} if name == 'trades' else {})}])
    gate(db, 'replay', metrics(tmp, total_trades=1, total_pnl=0), {'companion_artifacts': {name: companion}})
    assert response(client).status_code == expected


def test_summary_keeps_wfo_engine_error(setup):
    client, db, tmp = setup
    gate(db, 'replay', metrics(tmp))
    gid = gate(db, 'wfo', artifact(tmp / 'wfo.json', {}))
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_gate_results SET verdict='ENGINE_ERROR' WHERE id=?", (gid,))
    item = next(i for i in client.get('/api/campaigns/results/page').json()['items'] if i['kind'] == 'candidate_result')
    assert item['summary']['stages']['wfo'] == 'ENGINE_ERROR'


REPORT = '/api/campaigns/camp1/candidates/cand1/report'
RESULTS = '/api/campaigns/results/page'


@pytest.mark.parametrize('offset', [-1, 0])
def test_jd001_terminal_equity(setup, offset):  # S4/C2
    client, db, tmp = setup
    end_ns = 1777593600000000000  # Midnight after the last IS day.
    equity = artifact(tmp / 'equity.json', [
        {'timestamp': end_ns - 1_000_000_000, 'equity': 1000},
        {'timestamp': end_ns + offset, 'equity': 999},
    ])
    gate(db, 'replay', metrics(tmp), {'companion_artifacts': {'equity': equity}})
    r = response(client)
    assert r.status_code == 200, r.text
    if offset == -1:
        assert r.json()['replay']['equity']['points'][-1]['t'] == 1777593599999


def test_jd002_wfo_keeps_canonical_numeric_fields(setup):  # C2
    client, db, tmp = setup
    expected = {'total_pnl': 7, 'total_pnl_raw': 8,
                'total_pnl_pct_raw': 2.5, 'haircut_roundtrip_bps': 2}
    segment = {**expected, 'source_dir': 'C:/2026-05-01'}
    gate(db, 'wfo', artifact(tmp / 'wfo.json', {
        'strategy_yaml_sha256': 'a' * 64, 'verdict': 'PASS',
        'folds': [{'is_metrics': segment, 'oos_metrics': segment}],
    }))
    r = response(client)
    assert r.status_code == 200, r.text
    fold = r.json()['wfo']['folds'][0]
    assert (fold['is_metrics'], fold['oos_metrics']) == (expected, expected)


def test_jd003_compat_metrics_are_not_replay(setup):  # C2/C3
    client, db, tmp = setup
    path = Path(metrics(tmp)['path'])
    payload = json.loads(path.read_text())
    ref = artifact(path, {**payload, 'execution_mode': 'compat_fixed_slippage',
                          'result_class': 'COMPAT', 'cache_source': 'none'})
    gid = gate(db, 'replay', ref, {
        'result_class': 'COMPAT', 'gate_status': 'passed', 'reason': 'non-validated',
    })
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_gate_results SET verdict='INCONCLUSIVE' WHERE id=?", (gid,))
    r = response(client)
    item = next(i for i in client.get(RESULTS).json()['items']
                if i['kind'] == 'candidate_result')
    assert (r.status_code, item['summary'], item.get('summary_error')) == (409, None, 'integrity')


def test_jd004_summary_refuses_contradicted_cribado_pass(setup):  # C3
    client, db, tmp = setup
    gate(db, 'replay', metrics(tmp), {'result_class': 'VALIDATED'})
    ref = artifact(tmp / 'cribado.json', {
        'strategy_yaml_sha256': 'a' * 64, 'result_class': 'SCREENING', 'total_trades': 0,
    })
    gate(db, 'cribado', ref, {'result_class': 'SCREENING', 'signals_present': False})
    report = client.get(REPORT)
    assert report.status_code == 409 and "gate_id='cribado'" in report.text
    item = next(i for i in client.get(RESULTS).json()['items']
                if i['kind'] == 'candidate_result')
    assert item['summary'] is None or 'cribado' not in item['summary']['stages']


def test_jd006_oos_snapshot_failure_does_not_publish_source(tmp_path, monkeypatch):  # C1/C2
    from backend_nautilus.api import campaign_routes, campaign_actions
    monkeypatch.setattr(campaign_actions, '_RESULTS_ROOT', tmp_path / 'results')
    from backend_nautilus.tests import test_campaign_driver as d

    db, store = d._make_store(tmp_path)
    try:
        d._seed_campaign(db, 'camp1')
        d._seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
        d._seed_dual_replay_proof(store, tmp_path, consistent=True)
        d._seed_dual_wfo_proof(store, tmp_path)
        store._conn.execute("UPDATE campaign_candidates SET state='LATENCY_PASSED' WHERE candidate_id='cand1'")
        store._conn.commit()
        gid = gate(db, 'latency', artifact(tmp_path / 'latency.json', {}), {'age_days': 0})
        with sqlite3.connect(db) as con:
            con.execute(
                "INSERT INTO campaign_transitions "
                "(campaign_id,candidate_id,from_state,to_state,actor,ts_ms,gate_result_id) "
                "VALUES ('camp1','cand1','SCENARIOS_PASSED','LATENCY_PASSED','driver',0,?)",
                (gid,),
            )
        directory = tmp_path / f'{d._OOS_FROM}_{d._OOS_TO}'
        d._write_metrics(directory, {
            'date_from': d._OOS_FROM, 'date_to': d._OOS_TO, 'result_class': 'VALIDATED',
            'execution_mode': 'nautilus_trade_fill', 'total_pnl': 42,
        })
        driver = d._make_driver(store, tmp_path, job_manager=d._FakeJobManager([]))

        def denied(path):
            raise OSError('snapshot failure')

        monkeypatch.setattr(driver, '_snapshot_artifact', denied)
        d._run(driver.advance(now_ms=d._NOW_MS,
                             stage_inputs=d.StageInputs(oos_results_dir=str(directory))))
        monkeypatch.setattr(campaign_routes, '_DB_PATH', db)
        with TestClient(_make_test_app()) as client:
            report, perf = client.get(REPORT), response(client)
        assert (report.status_code, perf.status_code) == (200, 200)
        assert d._OOS_FROM not in report.text and d._OOS_TO not in report.text
        assert perf.json()['oos'] is None
    finally:
        store.close()
