"""Dual exit-model gates select the most severe result."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.reporting import _recompute_verdict, build_candidate_status_report
from backend_nautilus.campaign import driver as mod
from backend_nautilus.tests.test_dual_contract_probe import TAGS, setup, replay, advance, wfo
from pathlib import Path
import sqlite3

from backend_nautilus.campaign.errors import ReportIntegrityError
from backend_nautilus.tests import test_campaign_driver as h


@pytest.mark.parametrize('reason,expected', [
    ('max_hold_time', 'PASS'), ('exit_condition', 'PASS'),
    ('stop_loss', 'ENGINE_ERROR'), ('take_profit_1', 'ENGINE_ERROR'),
    ('take_profit_2', 'ENGINE_ERROR'), ('trailing_stop', 'ENGINE_ERROR'),
])
def test_identical_replay_companions_require_no_bracket_exit(tmp_path, reason, expected):
    import hashlib
    _, store = setup(tmp_path)
    def emit(tag):
        path = tmp_path / tag
        result = replay(path, tag)
        contents = {'equity': json.dumps([1000.0, 1001.0]).encode(),
                    'trades': json.dumps([{'exit_reason': reason, 'pnl_net': 1.0}]).encode()}
        metrics_path = path / 'metrics.json'
        metrics = json.loads(metrics_path.read_bytes())
        for key, raw in contents.items():
            (path / (key + '.json')).write_bytes(raw)
            metrics['companion_sha256'][key] = hashlib.sha256(raw).hexdigest()
        metrics_path.write_text(json.dumps(metrics), encoding='utf-8')
        return result
    result, _ = advance(tmp_path, store, [lambda tag=tag: emit(tag) for tag in TAGS])
    assert result.verdict.value == expected
    if expected == 'PASS':
        report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
        assert next(s for s in report.stages if s.gate_id == 'replay').verdict == 'PASS'


def test_wfo_snapshot_lost_before_rejection_stays_retryable(tmp_path, monkeypatch):
    _, store = setup(tmp_path)
    assert advance(tmp_path, store, [lambda tag=tag: replay(tmp_path / tag, tag) for tag in TAGS])[0].verdict.value == 'PASS'
    before = store.list_transitions('cand1')
    apply = mod.apply_gate_result
    def lose_snapshot(store, result, **kwargs):
        assert result.verdict.value == 'FAIL'
        Path(result.details['exit_models']['native']['artifact_path']).unlink()
        return apply(store, result, **kwargs)
    monkeypatch.setattr(mod, 'apply_gate_result', lose_snapshot)
    result, _ = advance(tmp_path, store, [lambda: wfo(tmp_path / 'native.json', 0, 'legacy'), lambda: wfo(tmp_path / 'legacy.json', 1, 'legacy')], stage_inputs=StageInputs(wfo_workers=2))
    assert result.verdict.value == 'ENGINE_ERROR'
    assert store.get_candidate('cand1')['state'] == 'REPLAY_PASSED'
    assert store.list_transitions('cand1') == before


@pytest.mark.parametrize('counts,classes,expected', [
    ((1, None), ('VALIDATED', 'VALIDATED'), 'FAIL'),
    ((None, 1), ('VALIDATED', 'VALIDATED'), 'FAIL'),
    ((20, 20), ('OTHER', 'VALIDATED'), 'INCONCLUSIVE'),
    ((20, 20), ('VALIDATED', 'OTHER'), 'INCONCLUSIVE'),
    ((20, 20), ('OTHER', 'OTHER'), 'INCONCLUSIVE'),
])
def test_mixed_replay_renders_in_status(tmp_path, counts, classes, expected):
    _, store = setup(tmp_path, 'MINTED')
    def screen():
        path = tmp_path / 'screen'
        h._write_metrics(path, dict(date_from=h._IS_FROM, date_to=h._IS_TO,
            result_class='SCREENING', execution_mode='nautilus_cache', total_trades=20,
            capital=1000, leverage=5, slippage_pct=0.02, fees_pct=0.05))
        return str(path), 'done', None
    assert advance(tmp_path, store, [screen])[0].verdict.value == 'PASS'
    result, _ = advance(tmp_path, store, [lambda i=i: replay(tmp_path / TAGS[i], TAGS[i], total_trades=counts[i], result_class=classes[i]) for i in range(2)])
    assert result.verdict.value == expected
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert next(x for x in report.stages if x.gate_id == 'replay').verdict == expected


@pytest.mark.parametrize('model', ['native', 'legacy'])
def test_unsealed_replay_report_refuses_forged_model_verdict(tmp_path, model):
    db, store = setup(tmp_path, 'MINTED')
    def screen():
        path = tmp_path / 'screen'
        h._write_metrics(path, dict(date_from=h._IS_FROM, date_to=h._IS_TO,
            result_class='SCREENING', execution_mode='nautilus_cache', total_trades=20,
            capital=1000, leverage=5, slippage_pct=0.02, fees_pct=0.05))
        return str(path), 'done', None
    assert advance(tmp_path, store, [screen])[0].verdict.value == 'PASS'
    result, _ = advance(tmp_path, store, [lambda tag=tag: replay(tmp_path / tag, tag, gate_status='untested') for tag in TAGS])
    assert result.verdict.value == 'INCONCLUSIVE'
    def report():
        return build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert next(s for s in report().stages if s.gate_id == 'replay').verdict == 'INCONCLUSIVE'
    row = store.list_gate_results('cand1')[-1]
    details = json.loads(row['details_json'])
    details['exit_models'][model].update(gate_status_present=False, verdict='PASS')
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), row['id']))
    with pytest.raises(ReportIntegrityError):
        report()


@pytest.mark.parametrize('model', ['native', 'legacy'])
def test_unsealed_wfo_report_refuses_forged_model_verdict(tmp_path, model):
    db, store = setup(tmp_path)
    assert advance(tmp_path, store, [lambda tag=tag: replay(tmp_path / tag, tag) for tag in TAGS])[0].verdict.value == 'PASS'
    def warning(i):
        path = tmp_path / f'wfo{i}.json'
        result = wfo(path, i, 'none')
        payload = json.loads(path.read_text(encoding='utf-8'))
        payload['verdict'] = 'WARNING'
        path.write_text(json.dumps(payload), encoding='utf-8')
        return result
    result, _ = advance(tmp_path, store, [lambda i=i: warning(i) for i in range(2)])
    assert result.verdict.value == 'INCONCLUSIVE'
    def report():
        return build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert next(s for s in report().stages if s.gate_id == 'wfo').verdict == 'INCONCLUSIVE'
    row = store.list_gate_results('cand1')[-1]
    details = json.loads(row['details_json'])
    details['exit_models'][model].update(wfo_verdict='PASS', verdict='PASS')
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), row['id']))
    with pytest.raises(ReportIntegrityError):
        report()


def test_wfo_engine_error_model_cannot_hide_stored_fail(tmp_path):
    db, store = setup(tmp_path)
    assert advance(tmp_path, store, [lambda tag=tag: replay(tmp_path / tag, tag) for tag in TAGS])[0].verdict.value == 'PASS'
    result, _ = advance(tmp_path, store, [lambda: wfo(tmp_path / 'native.json', 0, 'legacy'), lambda: wfo(tmp_path / 'legacy.json', 1, 'legacy')], stage_inputs=StageInputs(wfo_workers=2))
    assert result.verdict.value == 'FAIL'
    row = store.list_gate_results('cand1')[-1]
    details = json.loads(row['details_json'])
    details['exit_models']['legacy'].update(verdict='ENGINE_ERROR', reason='simulated execution error')
    before = store.list_transitions('cand1')
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), row['id']))
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert store.list_gate_results('cand1')[-1]['verdict'] == 'FAIL'
    assert store.get_candidate('cand1')['state'] == 'CANDIDATE_REJECTED'
    assert store.list_transitions('cand1') == before


@pytest.mark.parametrize('stage', ['replay', 'wfo'])
@pytest.mark.parametrize('verdict', ['ENGINE_ERROR', 'INCONCLUSIVE'])
@pytest.mark.parametrize('historical', [False, True])
def test_dual_report_refuses_tampered_combined_verdict(tmp_path, stage, verdict, historical):
    db, store = setup(tmp_path)
    counts = (20, 1) if stage == 'replay' else (20, 20)
    result, _ = advance(tmp_path, store, [lambda i=i: replay(tmp_path / TAGS[i], TAGS[i], total_trades=counts[i]) for i in range(2)])
    if stage == 'wfo':
        assert result.verdict.value == 'PASS'
        result, _ = advance(tmp_path, store, [lambda i=i: wfo(tmp_path / f'wfo{i}.json', i, 'legacy') for i in range(2)])
    assert result.verdict.value == 'FAIL'
    row = store.list_gate_results('cand1')[-1]
    before = store.list_transitions('cand1')
    with sqlite3.connect(db) as conn:
        details = json.loads(row['details_json'])
        if historical:
            details.pop('dual_verdict_rule')
        conn.execute('UPDATE campaign_gate_results SET verdict=?, details_json=? WHERE id=?', (verdict, json.dumps(details), row['id']))
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert store.get_candidate('cand1')['state'] == 'CANDIDATE_REJECTED'
    assert store.list_transitions('cand1') == before


def test_dual_engine_error_without_transition_renders(tmp_path):
    _, store = setup(tmp_path)
    assert advance(tmp_path, store, [lambda tag=tag: replay(tmp_path / tag, tag) for tag in TAGS])[0].verdict.value == 'PASS'
    before = store.list_transitions('cand1')
    result, _ = advance(tmp_path, store, [lambda i=i: wfo(tmp_path / f'wfo{i}.json', i, 'windows') for i in range(2)])
    assert result.verdict.value == 'ENGINE_ERROR'
    assert store.list_transitions('cand1') == before
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert next(s for s in report.stages if s.gate_id == 'wfo').verdict == 'ENGINE_ERROR'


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
    monkeypatch.setattr('backend_nautilus.campaign.stage_runs.verify_dual_pair', lambda stage, models: None)
    result = asyncio.run(driver._evaluate_stage(stage, ctx, StageInputs(), 0))
    assert result.verdict is expected
    if chosen:
        assert result.details['reason'].startswith(f'{chosen} exit model failed:')


@pytest.mark.parametrize('stage', ['replay', 'wfo'])
def test_shared_path_fails_closed_even_with_fail(tmp_path, stage):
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
    assert result.verdict is Verdict.ENGINE_ERROR
    assert result.details['reason'].startswith('pair exit model failed:')


@pytest.mark.parametrize('stage,problem', [('wfo', 'missing'), ('wfo', 'windows'), ('replay', 'leverage')])
def test_invalid_pair_does_not_reject(tmp_path, stage, problem, monkeypatch):
    import hashlib
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    state = 'REPLAY_PASSED' if stage == 'wfo' else 'CRIBADO_PASSED'
    _seed_candidate_at(db, 'camp1', 'cand1', state)
    ctx = GateContext('camp1', 'cand1', 'strategy', str(tmp_path), 1)
    results = []
    for i, verdict in enumerate((Verdict.INCONCLUSIVE, Verdict.FAIL)):
        path = tmp_path / f'{i}.json'
        tag = ('native_bracket', 'bar_close_heuristic')[i]
        payload = {'run': {}, 'folds': [{'is_window': [0, 1], 'oos_window': [2, 3 if i == 0 or problem != 'windows' else 4],
                                         'is_metrics': {'exit_model': tag}, 'oos_metrics': {'exit_model': tag}}],
                   'leverage': 1 if i == 0 or problem != 'leverage' else 2}
        path.write_text(json.dumps(payload), encoding='utf-8')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        results.append(GateResult(stage, 'camp1', 'cand1', verdict,
                                  None if i == 0 and problem == 'missing' else str(path), digest,
                                  {'reason': str(i), 'source_path': str(i), 'source_results_dir': str(i)}, 1))
    if stage == 'replay':
        monkeypatch.setattr('backend_nautilus.campaign.stage_runs.verify_replay_snapshots',
                            lambda models: [json.loads((tmp_path / f'{i}.json').read_bytes()) for i in range(2)])
    driver = object.__new__(CampaignDriver)
    driver._store, driver._active_run = store, None
    driver._resolve_min_trades = lambda: 10
    driver._evaluate_backtest_family = AsyncMock(side_effect=results)
    driver._evaluate_wfo = AsyncMock(side_effect=results)
    before = len(store.list_transitions('cand1'))
    result = asyncio.run(driver._evaluate_stage(stage, ctx, StageInputs(), 0))
    assert result.verdict is Verdict.ENGINE_ERROR
    apply_gate_result(store, result, ts_ms=1)
    assert store.get_candidate('cand1')['state'] == state
    assert len(store.list_transitions('cand1')) == before


def test_wfo_historical_and_versioned_rules(monkeypatch):
    models = {'native': {'verdict': 'INCONCLUSIVE', 'wfo_verdict': 'WARNING', 'accept_warning_opt_in': False},
              'legacy': {'verdict': 'FAIL', 'wfo_verdict': 'FAIL'}}
    assert _recompute_verdict('wfo', {'exit_models': models}, candidate_id='cand') is Verdict.INCONCLUSIVE
    assert _recompute_verdict('wfo', {'exit_models': models, 'dual_verdict_rule': 'severity-v1'}, candidate_id='cand') is Verdict.ENGINE_ERROR
    monkeypatch.setattr('backend_nautilus.campaign.stage_runs.verify_dual_pair', lambda stage, models: None)
    assert _recompute_verdict('wfo', {'exit_models': models, 'dual_verdict_rule': 'severity-v1'}, candidate_id='cand') is Verdict.FAIL


def test_replay_versioned_rule_rederives_both_models(monkeypatch):
    models = {'native': {'verdict': 'INCONCLUSIVE', 'result_class': 'OTHER', 'reason': 'missing historical feed'},
              'legacy': {'verdict': 'FAIL', 'result_class': 'VALIDATED', 'min_trades_check': {'below_min': True}}}
    assert _recompute_verdict('replay', {'exit_models': models, 'dual_verdict_rule': 'severity-v1'}, candidate_id='cand') is Verdict.ENGINE_ERROR
    monkeypatch.setattr('backend_nautilus.campaign.stage_runs.verify_dual_pair', lambda stage, models: None)
    assert _recompute_verdict('replay', {'exit_models': models, 'dual_verdict_rule': 'severity-v1'}, candidate_id='cand') is Verdict.FAIL


def test_reporting_rederives_worst_wfo_verdict(monkeypatch):
    monkeypatch.setattr('backend_nautilus.campaign.stage_runs.verify_dual_pair', lambda stage, models: None)
    models = {'native': {'verdict': 'INCONCLUSIVE', 'wfo_verdict': 'WARNING', 'accept_warning_opt_in': False},
              'legacy': {'verdict': 'FAIL', 'wfo_verdict': 'FAIL'}}
    assert _recompute_verdict('wfo', {'exit_models': models, 'dual_verdict_rule': 'severity-v1'}, candidate_id='cand') is Verdict.FAIL
    models['native'] = {'verdict': 'ENGINE_ERROR', 'reason': 'process failed'}
    assert _recompute_verdict('wfo', {'exit_models': models, 'dual_verdict_rule': 'severity-v1'}, candidate_id='cand') is Verdict.FAIL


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


def test_wfo_worst_fail_rejects_candidate(tmp_path, monkeypatch):
    monkeypatch.setattr('backend_nautilus.campaign.stage_runs.verify_dual_pair', lambda stage, models: None)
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
