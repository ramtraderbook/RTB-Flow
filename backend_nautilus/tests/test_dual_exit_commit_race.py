"""Snapshots must still be valid when the stage obtains its write lock."""
import asyncio
import json
from pathlib import Path

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _make_driver, _make_store, _seed_campaign,
    _seed_candidate_at, _seed_post_replay, _write_metrics, _write_wfo,
    _write_replay_companions, _IS_FROM, _IS_TO, _NOW_MS,
)


@pytest.mark.parametrize('stage,state', [('replay', 'CRIBADO_PASSED'), ('wfo', 'REPLAY_PASSED')])
@pytest.mark.parametrize('model', ['native', 'legacy'])
def test_snapshot_changes_before_write_lock_fail_closed(tmp_path, monkeypatch, stage, state, model):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    if stage == 'wfo':
        _seed_post_replay(store, tmp_path, db, 'camp1', 'cand1', state)
    else:
        _seed_candidate_at(db, 'camp1', 'cand1', state)
    paths = [tmp_path / 'native', tmp_path / 'legacy']
    def output(path):
        def make():
            tag = 'native_bracket' if path == paths[0] else 'bar_close_heuristic'
            if stage == 'replay':
                _write_metrics(path, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                                      'result_class': 'VALIDATED', 'total_trades': 20,
                                      'exit_model': tag})
                _write_replay_companions(path)
            else:
                _write_wfo(path, folds=[{'is_window': [_IS_FROM, _IS_FROM],
                                         'oos_window': [_IS_TO, _IS_TO],
                                         'is_metrics': {'exit_model': tag},
                                         'oos_metrics': {'exit_model': tag}}])
            return str(path), 'done', None
        return make
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([output(p) for p in paths]))
    original = store.apply_gate_evidence_and_transition
    def before_lock(**kwargs):
        models = json.loads(kwargs['details_json'])['exit_models']
        Path(models[model]['artifact_path']).write_bytes(b'altered snapshot')
        return original(**kwargs)
    monkeypatch.setattr(store, 'apply_gate_evidence_and_transition', before_lock)
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(), poll_interval_s=0))
    assert result.verdict == Verdict.ENGINE_ERROR
    assert 'snapshot' in result.details['reason']
    assert store.get_candidate('cand1')['state'] == state
    rows = [r for r in store.list_gate_results('cand1') if r['gate_id'] == stage]
    assert rows[-1]['verdict'] == 'ENGINE_ERROR'
    assert all(r['verdict'] != 'PASS' for r in rows)
    runs = [r for r in driver._stage_runs.list_runs('cand1') if r['stage'] == stage]
    assert runs and all(r['status'] != 'COMPLETE' for r in runs)
