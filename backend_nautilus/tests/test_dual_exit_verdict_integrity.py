"""The public driver must reject mismatched dual evidence before transition."""
import asyncio
import hashlib
import json

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _make_driver, _make_store, _seed_campaign,
    _seed_candidate_at, _seed_post_replay, _write_metrics, _write_wfo,
    _IS_FROM, _IS_TO, _NOW_MS,
)


@pytest.mark.parametrize('model,companion', [('native', 'equity'), ('native', 'trades'), ('legacy', 'equity'), ('legacy', 'trades')])
def test_replay_rejects_swapped_sealed_companion(tmp_path, model, companion):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    def output(name):
        def produce():
            path = tmp_path / name
            digest = hashlib.sha256(b'[]').hexdigest()
            _write_metrics(path, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                'result_class': 'VALIDATED', 'total_trades': 20,
                'exit_model': 'native_bracket' if name == 'native' else 'bar_close_heuristic',
                'companion_sha256': {'equity': digest, 'trades': digest}})
            for key in ('equity', 'trades'):
                (path / f'{key}.json').write_text('[1]' if (name, key) == (model, companion) else '[]', encoding='utf-8')
            return str(path), 'done', None
        return produce
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([output('native'), output('legacy')]))
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(), poll_interval_s=0))
    assert result.verdict == Verdict.ENGINE_ERROR
    assert store.get_candidate('cand1')['state'] == 'CRIBADO_PASSED'
    assert not any(row['verdict'] == 'PASS' and row['gate_id'] == 'replay' for row in store.list_gate_results('cand1'))


def test_replay_rejects_different_run_settings(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    def output(name):
        def produce():
            path = tmp_path / name
            _write_metrics(path, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                'result_class': 'VALIDATED', 'total_trades': 20,
                'leverage': 2 if name == 'native' else 3,
                'exit_model': 'native_bracket' if name == 'native' else 'bar_close_heuristic'})
            for key in ('equity', 'trades'):
                (path / f'{key}.json').write_text('[]', encoding='utf-8')
            return str(path), 'done', None
        return produce
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([output('native'), output('legacy')]))
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(), poll_interval_s=0))
    assert result.verdict == Verdict.ENGINE_ERROR
    assert 'mismatch' in result.details['reason']
    assert store.get_candidate('cand1')['state'] == 'CRIBADO_PASSED'


def test_wfo_rejects_different_run_settings(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_post_replay(store, tmp_path, db, 'camp1', 'cand1', 'REPLAY_PASSED')
    def output(name):
        def produce():
            path = tmp_path / (name + '.json')
            tag = 'native_bracket' if name == 'native' else 'bar_close_heuristic'
            _write_wfo(path, folds=[{'is_window': [_IS_FROM, _IS_FROM], 'oos_window': [_IS_TO, _IS_TO],
                'is_metrics': {'exit_model': tag}, 'oos_metrics': {'exit_model': tag}}])
            payload = json.loads(path.read_text(encoding='utf-8'))
            payload['run']['is_days'] = 60 if name == 'native' else 90
            path.write_text(json.dumps(payload), encoding='utf-8')
            return str(path), 'done', None
        return produce
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([output('native'), output('legacy')]))
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(), poll_interval_s=0))
    assert result.verdict == Verdict.ENGINE_ERROR
    assert 'run' in result.details['reason'] and 'mismatch' in result.details['reason']
    assert store.get_candidate('cand1')['state'] == 'REPLAY_PASSED'
    assert not any(row['verdict'] == 'PASS' and row['gate_id'] == 'wfo' for row in store.list_gate_results('cand1'))
