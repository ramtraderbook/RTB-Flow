import hashlib
import json

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.tests.test_campaign_driver import (
    _make_store, _seed_campaign, _seed_candidate_at, _make_driver,
    _FakeJobManager, _write_metrics, _run, _NOW_MS, _OOS_FROM, _OOS_TO,
)


def test_oos_recovers_after_bind_crash(tmp_path, monkeypatch):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'LATENCY_PASSED')
    output = tmp_path / 'oos'
    _write_metrics(output, {'date_from': _OOS_FROM, 'date_to': _OOS_TO, 'result_class': 'VALIDATED'})
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    def crash(*args):
        raise RuntimeError('interrupted')
    monkeypatch.setattr(driver, '_bind_oos_verdict_if_consuming', crash)
    with pytest.raises(RuntimeError):
        _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(oos_results_dir=str(output))))
    assert store.get_oos_status('camp1') == (True, False)
    fresh = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    _run(fresh.advance(now_ms=_NOW_MS))
    assert store.get_oos_status('camp1') == (True, True)


@pytest.mark.parametrize('damage', ['none', 'missing_snapshot', 'changed_replay', 'changed_paper', 'changed_testnet'])
def test_approval_checks_artifacts(tmp_path, damage):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'TESTNET_PASSED')
    snapshot = tmp_path / 'snapshot.json'
    snapshot.write_text('{}')
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    ref = {'path': str(snapshot), 'sha256': digest(snapshot)}
    session = {'snapshot_path': str(snapshot), 'snapshot_sha256': digest(snapshot)}
    paths = {}
    for gate in ('replay', 'paper', 'testnet'):
        path = tmp_path / (gate + '.json')
        paths[gate] = path
        path.write_text(json.dumps({'sessions': [{'snapshot_path': snapshot.name, 'snapshot_sha256': digest(snapshot)}]}) if gate == 'testnet' else '{}')
        details = {'accepted_sessions': [session], 'sessions_root': str(tmp_path)} if gate == 'testnet' else ({'artifact_refs': {name: ref for name in ('metrics', 'trades', 'snapshot')}} if gate == 'paper' else {})
        store._conn.execute('INSERT INTO campaign_gate_results (campaign_id,candidate_id,gate_id,verdict,artifact_path,artifact_sha256,details_json,produced_at_ms) VALUES (?,?,?,?,?,?,?,?)', ('camp1','cand1',gate,'PASS',str(path),digest(path),json.dumps(details),0))
    if damage == 'missing_snapshot':
        snapshot.unlink()
    elif damage.startswith('changed_'):
        paths[damage.removeprefix('changed_')].write_text('tampered')
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    result = _run(driver.advance(now_ms=_NOW_MS, allow_approved_for_real=True))
    assert result.verdict == (Verdict.PASS if damage == 'none' else Verdict.INCONCLUSIVE)
