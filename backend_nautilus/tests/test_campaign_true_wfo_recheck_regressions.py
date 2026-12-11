"""Public-interface regressions for true-WFO re-verification."""
import hashlib
import json
from pathlib import Path
import sys

import pytest

from backend_nautilus.approval import true_wfo_checkpoint as checkpoint
from backend_nautilus.campaign.search_cost import projection
from backend_nautilus.tests.test_campaign_true_wfo_checkpoint import env, run, WrapperRunner


def test_fabricated_wellformed_grid_binding_counts_each_dispatch(env):
    from backend_nautilus.approval.optimization_checkpoint import plan_digest
    store = env[2]
    assert run(env, WrapperRunner(), [])['state'] == 'TRUE_WFO_PASSED'
    before = projection(store._conn, 'c')
    assert (before['selection_trials'], before['validation_runs']) == (15, 9)
    row = next(r for r in store.list_dispatches('c') if r['trial_class'] == 'selection')
    payload = json.loads(row['trial_identity'])
    payload['grid_plan_sha256'] = 'f' * 64
    candidate = store.get_candidate_full('d')
    payload['plan_digest'] = plan_digest(payload['grid_plan_sha256'], tuple(store.get_in_sample_window('c')),
                                          payload['replay_identity'], candidate['approved_params_sha256'])
    params = json.loads(candidate['params_json'])
    params['true_wfo']['budget_margin'] = 0.0
    from backend_nautilus.campaign.authoring import compute_params_sha256
    payload['selection_plan_digest'] = plan_digest(payload['grid_plan_sha256'], tuple(store.get_in_sample_window('c')),
        payload['replay_identity'], compute_params_sha256(json.dumps(params)))
    for _ in range(2):
        store.record_dispatch_started('c', 'd', 'true_wfo', row['dispatch_type'], json.dumps(payload), 'selection', 9)
    after = projection(store._conn, 'c')
    assert (after['selection_trials'], after['validation_runs']) == (17, 9)


@pytest.mark.parametrize('bad', [1, 'true', -0.0])
def test_fold_partial_flag_recovery_refuses_nonboolean(env, monkeypatch, bad):
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(pnl=-10), [])
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    progress = artifact.with_name('progress.json')
    evidence = json.loads(artifact.read_bytes())
    evidence['folds'][0]['partial'] = bad
    artifact.write_text(json.dumps(evidence))
    before = artifact.read_bytes(), progress.read_bytes()
    result = run(env, lambda *args, **kwargs: pytest.fail('must not dispatch'), [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    assert 'invalid partial flag' in result['error']
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert not env[2].list_gate_results('d')


@pytest.mark.parametrize('field,bad', [('fees_pct', -0.0), ('initial_capital', 500), ('leverage', 5.0)])
def test_machine_refuses_same_bad_economics_as_checkpoint(env, monkeypatch, field, bad):
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.machine import apply_gate_result
    store = env[2]
    if field == 'fees_pct':
        store._conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?',
                            (json.dumps({'execution': {'fees_pct': 0.0}}), 'c'))
    wrapper = sys.modules[WrapperRunner.__module__].wrapper
    execute = wrapper.execute
    def modified(args, backtest):
        def child(command):
            result = backtest(command)
            path = Path(command[command.index('--output') + 1], 'metrics.json')
            metrics = json.loads(path.read_bytes())
            metrics[field] = bad
            path.write_text(json.dumps(metrics))
            return result
        return execute(args, child)
    monkeypatch.setattr(wrapper, 'execute', modified)
    assert run(env, WrapperRunner(pnl=-10), [])['status'] == 'BLOCKED'
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    raw = artifact.read_bytes()
    evidence = json.loads(raw)
    assert evidence['verdict'] == 'FAIL'
    gate = GateResult(gate_id='true_wfo', campaign_id='c', candidate_id='d', verdict=Verdict.FAIL,
                      artifact_path=str(artifact), artifact_sha256=hashlib.sha256(raw).hexdigest(),
                      details={'true_wfo_evidence': evidence}, produced_at_ms=10)
    ident = apply_gate_result(store, gate, ts_ms=10)
    row = next(r for r in store.list_gate_results('d') if r['id'] == ident)
    assert row['verdict'] == 'ENGINE_ERROR'
    assert f'child economics mismatch: {field}' in json.loads(row['details_json'])['reason']
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'


def test_hidden_partial_forward_economics_fail_identically_without_progress(env, monkeypatch):
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.machine import apply_gate_result
    store = env[2]
    store._conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?',
                        (json.dumps({'execution': {'slippage_pct': 0.0}}), 'c'))
    wrapper = sys.modules[WrapperRunner.__module__].wrapper
    execute = wrapper.execute
    def modified(args, backtest):
        def child(command):
            result = backtest(command)
            get = lambda flag: command[command.index(flag) + 1]
            path = Path(get('--output'), 'metrics.json')
            metrics = json.loads(path.read_bytes())
            metrics['slippage_pct'] = -0.0 if get('--from') == '2026-01-13' else 0.0
            if '--legacy-bar-exits' in command and get('--from') == '2026-01-01':
                metrics['native_open_trades'] = 1
            path.write_text(json.dumps(metrics))
            return result
        return execute(args, child)
    monkeypatch.setattr(wrapper, 'execute', modified)
    result = run(env, WrapperRunner(), [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    row = store.list_gate_results('d')[-1]
    assert row['verdict'] == 'ENGINE_ERROR'
    assert 'child economics mismatch: slippage_pct' in json.loads(row['details_json'])['reason']
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    raw = artifact.read_bytes()
    evidence = json.loads(raw)
    assert evidence['stopped_at'] == {'fold': 0, 'stage': 'legacy_train'}
    artifact.with_name('progress.json').rename(artifact.with_name('archived-progress.json'))
    gate = GateResult(gate_id='true_wfo', campaign_id='c', candidate_id='d', verdict=Verdict.INCONCLUSIVE,
                      artifact_path=str(artifact), artifact_sha256=hashlib.sha256(raw).hexdigest(),
                      details={'true_wfo_evidence': evidence}, produced_at_ms=10)
    ident = apply_gate_result(store, gate, ts_ms=10)
    row = next(r for r in store.list_gate_results('d') if r['id'] == ident)
    assert row['verdict'] == 'ENGINE_ERROR'
    assert 'child economics mismatch: slippage_pct' in json.loads(row['details_json'])['reason']
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'


@pytest.mark.parametrize('source,target', [('native_bracket', 'bar_close_heuristic'),
                                          ('bar_close_heuristic', 'native_bracket')])
def test_partial_forward_sibling_substitution_refused_by_report_and_machine(env, source, target):
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.errors import ReportIntegrityError
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    store = env[2]
    prior = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='prior_wfo',
        verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=1)
    store._conn.execute('INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,gate_result_id) VALUES (?,?,?,?,?,?,?)',
                        ('c', 'd', 'REPLAY_PASSED', 'WFO_PASSED', 1, 'test', prior))
    store._conn.commit()
    assert run(env, WrapperRunner(open_legacy=True), [])['error'] == 'true WFO: INCONCLUSIVE'
    report = build_candidate_status_report(store, campaign_id='c', candidate_id='d')
    assert next(s for s in report.stages if s.gate_id == 'true_wfo').integrity_checked
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    raw = artifact.read_bytes()
    evidence = json.loads(raw)
    fold = evidence['folds'][-1]
    point, window = fold['selection']['winner']['point_id'], '_'.join(fold['forward_window'])
    paths = {model: artifact.parent / model / window / point / 'metrics.json'
             for model in ('native_bracket', 'bar_close_heuristic')}
    assert paths[source].read_bytes() != paths[target].read_bytes()
    paths[target].write_bytes(paths[source].read_bytes())
    with pytest.raises(ReportIntegrityError, match='invalid true WFO dispatch evidence'):
        build_candidate_status_report(store, campaign_id='c', candidate_id='d')
    gate = GateResult(gate_id='true_wfo', campaign_id='c', candidate_id='d', verdict=Verdict.INCONCLUSIVE,
                      artifact_path=str(artifact), artifact_sha256=hashlib.sha256(raw).hexdigest(),
                      details={'true_wfo_evidence': evidence}, produced_at_ms=10)
    ident = apply_gate_result(store, gate, ts_ms=10)
    row = next(r for r in store.list_gate_results('d') if r['id'] == ident)
    assert row['verdict'] == 'ENGINE_ERROR'
    assert 'child metrics hash mismatch' in json.loads(row['details_json'])['reason']
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'


def test_sealed_completed_report_does_not_depend_on_progress(env):
    from backend_nautilus.campaign.reporting import build_candidate_status_report, build_run_report
    store = env[2]
    assert run(env, WrapperRunner(), [])['state'] == 'TRUE_WFO_PASSED'
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    progress = artifact.with_name('progress.json')
    original = artifact.read_bytes()
    progress.rename(progress.with_name('archived-progress.json'))
    report = build_candidate_status_report(store, campaign_id='c', candidate_id='d')
    panel = next(stage for stage in report.stages if stage.gate_id == 'true_wfo')
    assert panel.integrity_checked and panel.verdict == 'PASS'
    assert panel.details['dsr'] == {'n_trials': 15, 'n_returns': 30, 'dsr': 1.0}
    cost = build_run_report(store, campaign_id='c', candidate_id='d').search_cost
    assert (cost['selection_trials'], cost['validation_runs']) == (15, 9)
    assert artifact.read_bytes() == original
