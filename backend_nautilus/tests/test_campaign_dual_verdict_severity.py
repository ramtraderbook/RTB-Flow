"""Dual exit-model gates select the most severe result."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.reporting import _recompute_verdict


CASES = [
    (Verdict.INCONCLUSIVE, Verdict.FAIL, Verdict.FAIL, 'legacy'),
    (Verdict.FAIL, Verdict.INCONCLUSIVE, Verdict.FAIL, 'native'),
    (Verdict.ENGINE_ERROR, Verdict.FAIL, Verdict.FAIL, 'legacy'),
    (Verdict.INCONCLUSIVE, Verdict.ENGINE_ERROR, Verdict.ENGINE_ERROR, 'legacy'),
    (Verdict.PASS, Verdict.FAIL, Verdict.FAIL, 'legacy'),
    (Verdict.PASS, Verdict.PASS, Verdict.PASS, None),
    (Verdict.FAIL, Verdict.FAIL, Verdict.FAIL, 'native'),
]


@pytest.mark.parametrize('stage', ['replay', 'wfo'])
@pytest.mark.parametrize('native,legacy,expected,chosen', CASES)
def test_dual_severity(tmp_path, monkeypatch, stage, native, legacy, expected, chosen):
    ctx = GateContext('camp', 'cand', 'strategy', str(tmp_path), 1)
    results = []
    for i, verdict in enumerate((native, legacy)):
        path = tmp_path / f'{i}.json'
        path.write_text(json.dumps({'run': {}, 'folds': []}), encoding='utf-8')
        details = {'reason': f'reason-{i}', 'source_results_dir': str(i), 'source_path': str(i)}
        results.append(GateResult(stage, 'camp', 'cand', verdict, str(path), 'hash', details, 1))
    driver = object.__new__(CampaignDriver)
    driver._store = None
    driver._active_run = None
    driver._resolve_min_trades = lambda: 10
    driver._evaluate_backtest_family = AsyncMock(side_effect=results)
    driver._evaluate_wfo = AsyncMock(side_effect=results)
    monkeypatch.setattr('backend_nautilus.campaign.stage_runs.verify_replay_snapshots', lambda models: None)
    result = asyncio.run(driver._evaluate_stage(stage, ctx, StageInputs(), 0))
    assert result.verdict is expected
    if chosen:
        assert result.details['reason'].startswith(f'{chosen} exit model failed:')


@pytest.mark.parametrize('stage', ['replay', 'wfo'])
def test_shared_path_does_not_downgrade_fail(tmp_path, stage):
    ctx = GateContext('camp', 'cand', 'strategy', str(tmp_path), 1)
    results = [GateResult(stage, 'camp', 'cand', verdict, None, None,
                          {'reason': str(i), 'source_results_dir': 'shared', 'source_path': 'shared'}, 1)
               for i, verdict in enumerate((Verdict.INCONCLUSIVE, Verdict.FAIL))]
    driver = object.__new__(CampaignDriver)
    driver._store = None
    driver._active_run = None
    driver._resolve_min_trades = lambda: 10
    driver._evaluate_backtest_family = AsyncMock(side_effect=results)
    driver._evaluate_wfo = AsyncMock(side_effect=results)
    result = asyncio.run(driver._evaluate_stage(stage, ctx, StageInputs(), 0))
    assert result.verdict is Verdict.FAIL
    assert result.details['reason'].startswith('legacy exit model failed:')


def test_reporting_rederives_worst_wfo_verdict():
    models = {'native': {'verdict': 'INCONCLUSIVE', 'wfo_verdict': 'WARNING', 'accept_warning_opt_in': False},
              'legacy': {'verdict': 'FAIL', 'wfo_verdict': 'FAIL'}}
    assert _recompute_verdict('wfo', {'exit_models': models}, candidate_id='cand') is Verdict.FAIL
    models['native'] = {'verdict': 'ENGINE_ERROR', 'reason': 'process failed'}
    assert _recompute_verdict('wfo', {'exit_models': models}, candidate_id='cand') is Verdict.FAIL


def test_verified_replay_fail_rejects_candidate(tmp_path):
    from backend_nautilus.campaign.store import CampaignStore
    from backend_nautilus.tests.test_campaign_dual_replay import run_replay

    result, _, _ = run_replay(tmp_path, trades=(20, 2))
    assert result.verdict is Verdict.FAIL
    assert result.details['reason'].startswith('legacy exit model failed:')
    store = CampaignStore(str(tmp_path / 'campaign.db'))
    assert store.get_candidate('cand1')['state'] == 'CANDIDATE_REJECTED'


def test_unverifiable_replay_fail_is_retryable_engine_error(tmp_path):
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    result = GateResult('replay', 'camp1', 'cand1', Verdict.FAIL, None, None,
                        {'exit_models': {}, 'reason': 'model failed'}, 1)
    apply_gate_result(store, result, ts_ms=1)
    evidence = store.list_gate_results('cand1')[-1]
    assert evidence['verdict'] == 'ENGINE_ERROR'
    assert json.loads(evidence['details_json'])['reason'].startswith('replay snapshot verification failed:')
    assert store.get_candidate('cand1')['state'] == 'CRIBADO_PASSED'


def test_wfo_worst_fail_rejects_candidate(tmp_path):
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'REPLAY_PASSED')
    ctx = GateContext('camp1', 'cand1', 'strategy', str(tmp_path), 1)
    stage = 'wfo'
    results = [GateResult(stage, 'camp1', 'cand1', verdict, None, None,
                          {'reason': str(i)}, 1)
               for i, verdict in enumerate((Verdict.INCONCLUSIVE, Verdict.FAIL))]
    driver = object.__new__(CampaignDriver)
    driver._store = store
    driver._active_run = None
    driver._resolve_min_trades = lambda: 10
    driver._evaluate_backtest_family = AsyncMock(side_effect=results)
    driver._evaluate_wfo = AsyncMock(side_effect=results)
    result = asyncio.run(driver._evaluate_stage(stage, ctx, StageInputs(), 0))
    apply_gate_result(store, result, ts_ms=1)
    assert store.get_candidate('cand1')['state'] == 'CANDIDATE_REJECTED'
