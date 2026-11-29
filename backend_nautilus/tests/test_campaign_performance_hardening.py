import hashlib
import json
from pathlib import Path

import pytest

from backend_nautilus.tests.test_campaign_performance import setup, artifact, gate, metrics, response

from backend_nautilus.campaign import performance
from backend_nautilus.campaign.errors import ReportIntegrityError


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
