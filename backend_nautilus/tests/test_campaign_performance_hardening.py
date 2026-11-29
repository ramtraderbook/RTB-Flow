import pathlib
import hashlib
import json
from pathlib import Path

import pytest

from backend_nautilus.tests.test_campaign_performance import setup, artifact, gate, metrics, response

from backend_nautilus.campaign import performance
from backend_nautilus.campaign.errors import ReportIntegrityError


def test_foreign_snapshot_binding_is_rejected(setup):
    client, db, tmp = setup
    companion = artifact(tmp / 'foreign.json', [{'entry_time': '2026-01-01T00:00:00Z'}])
    replay = metrics(tmp)
    gate(db, 'replay', replay, {'companion_artifacts': {'trades': companion},
        'companion_binding': {'candidate_id': 'other-candidate', 'gate_id': 'replay',
                              'metrics_sha256': replay['sha256'],
                              'digests': {'trades': companion['sha256']}}})
    assert response(client).status_code == 409


def test_legacy_snapshot_is_only_digest_verified(setup):
    import sqlite3
    client, db, tmp = setup
    companion = artifact(tmp / 'trades.json', [])
    gate(db, 'replay', metrics(tmp, total_trades=0, total_pnl=0), {'companion_artifacts': {'trades': companion}})
    with sqlite3.connect(db) as con:
        row = con.execute('SELECT id, details_json FROM campaign_gate_results').fetchone()
        details = json.loads(row[1])
        del details['companion_binding']
        con.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), row[0]))
    assert response(client).json()['replay']['trades']['status'] == 'digest_verified'


@pytest.mark.parametrize('stage,name,series', [
    ('replay', 'trades', [{'pnl_net': 999}]),
    ('replay', 'equity', [{'timestamp': '2026-01-01T00:00:00Z', 'equity': 999}]),
    ('oos', 'trades', [{'pnl_net': 999}]),
    ('oos', 'equity', [{'timestamp': '2026-01-01T00:00:00Z', 'equity': 999}]),
])
def test_coordinated_foreign_snapshot_swap_rejected(setup, stage, name, series):
    client, db, tmp = setup
    ref = artifact(tmp / 'metrics.json', {
        'strategy_yaml_sha256': 'a' * 64, 'date_from': '2026-01-01',
        'date_to': '2026-04-30', 'execution_mode': 'nautilus_trade_fill',
        'total_trades': 1, 'total_pnl': 5, 'initial_capital': 100, 'final_capital': 105,
    })
    foreign = artifact(tmp / 'foreign.json', series)
    gate(db, stage, ref, {'companion_artifacts': {name: foreign}}, bind_oos=stage == 'oos')
    assert response(client).status_code == 409


@pytest.mark.parametrize('stage', ['replay', 'oos'])
def test_matching_companions_and_rounding_are_accepted(setup, stage):
    client, db, tmp = setup
    ref = artifact(tmp / 'metrics.json', {
        'strategy_yaml_sha256': 'a' * 64, 'date_from': '2026-01-01',
        'date_to': '2026-04-30', 'execution_mode': 'nautilus_trade_fill',
        'total_trades': 2, 'total_pnl': 5, 'initial_capital': 100, 'final_capital': 105,
    })
    trades = artifact(tmp / 'trades.json', [{'pnl_net': 2}, {'pnl_net': 3.00001}])
    equity = artifact(tmp / 'equity.json', [
        {'timestamp': '2026-01-02T00:00:00Z', 'equity': 105},
        {'timestamp': '2026-01-01T00:00:00Z', 'equity': 100},
    ])
    gate(db, stage, ref, {'companion_artifacts': {'trades': trades, 'equity': equity}}, bind_oos=stage == 'oos')
    r = response(client)
    assert r.status_code == 200
    if stage == 'replay':
        assert r.json()['replay']['trades']['status'] == 'snapshot_verified'
    else:
        assert 'trades' not in r.json()['oos'] and 'equity' not in r.json()['oos']


def test_oversized_integer_is_not_a_number():
    assert not performance._number(10 ** 400)


@pytest.mark.parametrize('reason', ['END_OF_DATA', 'max_hold_time', 'exit_condition', 'tape_exhaustion', 'nautilus_position_closed'])
def test_real_exit_labels_survive(reason):
    assert performance._trade({'exit_reason': reason})['exit_reason'] == reason
    assert reason in performance._breakdowns({'by_exit_reason': {reason: {'count': 2}}})['by_exit_reason']


@pytest.mark.parametrize('refs', [None, [], {'unknown': {}}])
def test_declared_malformed_companions_rejected(refs):
    with pytest.raises(ReportIntegrityError):
        performance._companion({}, {'companion_artifacts': refs}, 'equity', 'candidate')


def test_typed_fill_model_and_decay_scoreable(setup):
    client, db, tmp = setup
    path = Path(metrics(tmp)['path'])
    payload = json.loads(path.read_text())
    payload['fill_model'] = {'prob_fill_on_limit': 0.5, 'prob_slippage': 0.2, 'seed': 42, 'secret': {'path': 'private'}}
    gate(db, 'replay', artifact(path, payload))
    gate(db, 'wfo', artifact(tmp / 'wfo.json', {'strategy_yaml_sha256': 'a' * 64, 'verdict': 'PASS', 'decay_scoreable': False, 'folds': []}))
    r = response(client)
    assert r.status_code == 200
    assert r.json()['replay']['execution']['fill_model'] == {'prob_fill_on_limit': 0.5, 'prob_slippage': 0.2, 'seed': 42}
    assert r.json()['wfo']['summary']['decay_scoreable'] is False


def test_fill_model_discards_invalid_values():
    assert performance._fill_model({'prob_fill_on_limit': True, 'prob_slippage': 2, 'seed': '42', 'nested': {'secret': 1}}) == {}


def test_large_finite_timestamp_does_not_crash():
    assert performance._epoch_ms(1e308) is None


def test_snapshot_reference_outside_and_symlink_refused(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions
    root = tmp_path / 'root'
    snapshots = root / '.campaign_snapshots'
    snapshots.mkdir(parents=True)
    monkeypatch.setattr(campaign_actions, '_RESULTS_ROOT', root)
    outside = tmp_path / 'outside.json'
    outside.write_text('[]')
    digest = hashlib.sha256(outside.read_bytes()).hexdigest()
    with pytest.raises(ReportIntegrityError):
        performance._verified_companion({'path': str(outside), 'sha256': digest}, 'c', 'replay', 'equity')
    link = snapshots / (digest + '.json')
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip('symlinks unavailable')
    with pytest.raises(ReportIntegrityError):
        performance._verified_companion({'path': str(link), 'sha256': digest}, 'c', 'replay', 'equity')


@pytest.mark.parametrize('use_default', [False, True])
def test_writer_snapshot_read_with_configured_root(tmp_path, monkeypatch, use_default):
    from backend_nautilus.api import campaign_actions
    from backend_nautilus.tests import test_campaign_driver as d
    db, store = d._make_store(tmp_path)
    if use_default:
        monkeypatch.chdir(tmp_path)
        driver = d.CampaignDriver(store, campaign_id='camp1', candidate_id='cand1', strategy_name=d._STRATEGY,
                                  strategies_dir=str(tmp_path / 'strategies'), logs_dir=str(tmp_path / 'logs'),
                                  job_manager=d._FakeJobManager([]))
        assert driver._results_root == 'results'
        root = tmp_path / 'results'
    else:
        driver = d._make_driver(store, tmp_path, job_manager=d._FakeJobManager([]))
        root = Path(driver._results_root)
    monkeypatch.setattr(campaign_actions, '_RESULTS_ROOT', root)
    source = tmp_path / 'source.json'
    source.write_text('[]')
    path, data = driver._snapshot_artifact(str(source))
    assert performance._verified_companion({'path': path, 'sha256': hashlib.sha256(data).hexdigest()}, 'c', 'replay', 'equity') == b'[]'
    store.close()


def _sealed_metrics(tmp, sealed):
    return artifact(tmp / 'metrics.json', {
        'strategy_yaml_sha256': 'a' * 64, 'date_from': '2026-01-01',
        'date_to': '2026-04-30', 'execution_mode': 'nautilus_trade_fill',
        'total_trades': 2, 'total_pnl': 5, 'companion_sha256': sealed,
    })


@pytest.mark.parametrize('stage', ['replay', 'oos'])
def test_sealed_metrics_refuse_foreign_companion_with_identical_aggregates(setup, stage):
    client, db, tmp = setup
    own = artifact(tmp / 'own.json', [{'pnl_net': 2}, {'pnl_net': 3}])
    foreign = artifact(tmp / 'foreign.json', [{'pnl_net': 1}, {'pnl_net': 4}])
    ref = _sealed_metrics(tmp, {'trades': own['sha256']})
    gate(db, stage, ref, {'companion_artifacts': {'trades': foreign}}, bind_oos=stage == 'oos')
    assert response(client).status_code == 409


def test_sealed_metrics_matching_companion_is_snapshot_verified(setup):
    client, db, tmp = setup
    own = artifact(tmp / 'own.json', [{'pnl_net': 2}, {'pnl_net': 3}])
    ref = _sealed_metrics(tmp, {'trades': own['sha256']})
    gate(db, 'replay', ref, {'companion_artifacts': {'trades': own}})
    r = response(client)
    assert r.status_code == 200
    assert r.json()['replay']['trades']['status'] == 'snapshot_verified'


@pytest.mark.parametrize('stage', ['replay', 'oos'])
def test_sealed_mismatch_is_refused_even_under_another_snapshot_root(setup, stage):
    import hashlib as _h
    import sqlite3
    client, db, tmp = setup
    own = artifact(tmp / 'own.json', [{'pnl_net': 2}, {'pnl_net': 3}])
    body = json.dumps([{'pnl_net': 1}, {'pnl_net': 4}]).encode()
    digest = _h.sha256(body).hexdigest()
    other = tmp / 'elsewhere' / '.campaign_snapshots'
    other.mkdir(parents=True)
    (other / (digest + '.json')).write_bytes(body)
    ref = _sealed_metrics(tmp, {'trades': own['sha256']})
    gid = gate(db, stage, ref, {'companion_artifacts': {'trades': own}}, bind_oos=stage == 'oos')
    with sqlite3.connect(db) as con:
        details = json.loads(con.execute('SELECT details_json FROM campaign_gate_results WHERE id=?', (gid,)).fetchone()[0])
        details['companion_artifacts']['trades'] = {'path': str(other / (digest + '.json')), 'sha256': digest}
        details['companion_binding']['digests']['trades'] = digest
        con.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), gid))
    r = response(client)
    assert r.status_code == 409, r.text


def test_companion_path_with_nul_is_refused(setup):
    import sqlite3
    client, db, tmp = setup
    own = artifact(tmp / 'own.json', [{'pnl_net': 2}, {'pnl_net': 3}])
    gid = gate(db, 'replay', metrics(tmp), {'companion_artifacts': {'trades': own}})
    with sqlite3.connect(db) as con:
        details = json.loads(con.execute('SELECT details_json FROM campaign_gate_results WHERE id=?', (gid,)).fetchone()[0])
        snapshot = pathlib.Path(own['path'])
        details['companion_artifacts']['trades']['path'] = str(snapshot.parent.parent / 'x\x00' / '.campaign_snapshots' / snapshot.name)
        con.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), gid))
    r = response(client)
    assert r.status_code == 409, r.text
