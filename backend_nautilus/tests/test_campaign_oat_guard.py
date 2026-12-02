import json

from backend_nautilus.campaign import authoring
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _NOW_MS, _make_driver, _make_store, _read_candidate,
    _run, _seed_campaign, _seed_candidate_at, _seed_dual_replay_proof, _write_robustness,
)


def test_oat_declaration_never_passes_on_dsr_alone(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    _seed_dual_replay_proof(store, tmp_path)
    store._conn.execute("UPDATE campaign_candidates SET state='WFO_PASSED' WHERE candidate_id='cand1'")
    store._conn.commit()
    params = json.dumps({'oat': {'parameters': {'cooldown_seconds': {'step': 1, 'n_steps': 1}}}})
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, approved_params_sha256=?, owner_approval_ts_ms=1 WHERE candidate_id=?', (params, authoring.compute_params_sha256(params), 'cand1'))
    store._conn.commit()
    path = tmp_path / 'robustness.json'
    _write_robustness(path)
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(
        robustness_json_path=str(path), sensitivity_thresholds=SensitivityThresholds(dsr_min=0.5))))
    assert result.verdict != Verdict.PASS
    assert _read_candidate(db, 'cand1')['state'] == 'WFO_PASSED'
