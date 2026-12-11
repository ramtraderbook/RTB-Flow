"""Public-interface regressions for final true-WFO integrity boundaries."""
import json
from pathlib import Path
import sys

import pytest

from backend_nautilus.approval import true_wfo_checkpoint as checkpoint
from backend_nautilus.campaign.search_cost import projection
from backend_nautilus.tests.test_campaign_true_wfo_checkpoint import env, run, WrapperRunner


@pytest.mark.parametrize('bad_grid', ['not-a-grid-hash', 'A' * 64, 'a' * 63])
def test_invalid_grid_hash_cannot_verify_or_merge_dispatches(env, bad_grid):
    from backend_nautilus.approval.optimization_checkpoint import plan_digest
    store = env[2]
    candidate = store.get_candidate_full('d')
    replay = 'a' * 64
    payload = {'yaml_sha256': candidate['yaml_sha256'], 'window_from': '2026-01-01',
               'window_to': '2026-01-10', 'execution_config': {'capital': 500.0},
               'plan_bound': True, 'grid_plan_sha256': bad_grid,
               'replay_identity': replay,
               'plan_digest': plan_digest(bad_grid, tuple(store.get_in_sample_window('c')),
                                          replay, candidate['approved_params_sha256'])}
    for _ in range(2):
        store.record_dispatch_started('c', 'd', 'true_wfo', 'replay', json.dumps(payload), 'selection', 1)
    assert projection(store._conn, 'c')['selection_trials'] >= 2


@pytest.mark.parametrize('field', ['grid_plan_sha256', 'replay_identity', 'plan_digest', 'yaml_sha256', 'selection_plan_digest'])
def test_invalid_bound_hashes_are_counted_individually(env, field):
    from backend_nautilus.approval.optimization_checkpoint import plan_digest
    store = env[2]
    candidate = store.get_candidate_full('d')
    grid, replay = 'a' * 64, 'b' * 64
    payload = {'yaml_sha256': candidate['yaml_sha256'], 'window_from': '2026-01-01',
               'window_to': '2026-01-10', 'execution_config': {'capital': 500.0},
               'plan_bound': True, 'grid_plan_sha256': grid, 'replay_identity': replay,
               'plan_digest': plan_digest(grid, tuple(store.get_in_sample_window('c')),
                                          replay, candidate['approved_params_sha256'])}
    payload[field] = 'not-a-sha256'
    if field in ('grid_plan_sha256', 'replay_identity'):
        payload['plan_digest'] = plan_digest(payload['grid_plan_sha256'], tuple(store.get_in_sample_window('c')),
                                             payload['replay_identity'], candidate['approved_params_sha256'])
    for _ in range(2):
        store.record_dispatch_started('c', 'd', 'true_wfo', 'replay', json.dumps(payload), 'selection', 1)
    assert projection(store._conn, 'c')['selection_trials'] >= 2


def test_well_formed_but_wrong_budget_hash_counts_individually(env):
    from backend_nautilus.approval.optimization_checkpoint import plan_digest
    store = env[2]
    candidate = store.get_candidate_full('d')
    grid, replay = 'a' * 64, 'b' * 64
    payload = {'yaml_sha256': candidate['yaml_sha256'], 'window_from': '2026-01-01',
               'window_to': '2026-01-10', 'execution_config': {'capital': 500.0},
               'plan_bound': True, 'grid_plan_sha256': grid, 'replay_identity': replay,
               'plan_digest': plan_digest(grid, tuple(store.get_in_sample_window('c')),
                                          replay, candidate['approved_params_sha256']),
               'selection_plan_digest': 'f' * 64}
    for _ in range(2):
        store.record_dispatch_started('c', 'd', 'true_wfo', 'replay', json.dumps(payload), 'selection', 1)
    assert projection(store._conn, 'c')['selection_trials'] >= 2


@pytest.mark.parametrize('bad', ['1e309', '-1e309', 'NaN', 'Infinity', '-Infinity'])
def test_nonfinite_dispatch_economics_rejected_at_public_append(env, bad):
    store = env[2]
    before = len(store.list_dispatches('c'))
    with pytest.raises(ValueError, match='finite'):
        store.record_dispatch_started('c', 'd', 'true_wfo', 'replay',
            '{"execution_config":{"capital":' + bad + '}}', 'selection', 1)
    assert len(store.list_dispatches('c')) == before


def test_projection_counts_unprojectable_imports_individually(env):
    store = env[2]
    for _ in range(2):
        did = store.record_dispatch_started('c', 'd', 'optimization', 'replay', '{}', 'selection', 1)
        store._conn.execute('UPDATE campaign_dispatch_ledger SET trial_identity=? WHERE dispatch_id=?',
                            ('{"execution_config":{"capital":1e309}}', did))
    store._conn.commit()
    assert projection(store._conn, 'c')['selection_trials'] >= 2


@pytest.mark.parametrize('bad', [1, 0, 0.0, 'x', float('nan'), float('inf'), -0.0])
def test_nonboolean_partial_flag_cannot_recover_complete_fail(env, monkeypatch, bad):
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(pnl=-10), [])
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    progress = artifact.with_name('progress.json')
    evidence = json.loads(artifact.read_bytes())
    assert evidence['verdict'] == 'FAIL'
    evidence['partial'] = bad
    artifact.write_text(json.dumps(evidence))
    before = artifact.read_bytes(), progress.read_bytes()
    result = run(env, lambda *args, **kwargs: pytest.fail('must not dispatch'), [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    assert 'invalid partial flag' in result['error']
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert not env[2].list_gate_results('d')


def test_boolean_false_partial_flag_preserves_valid_fail_recovery(env, monkeypatch):
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(pnl=-10), [])
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    progress = artifact.with_name('progress.json')
    evidence = json.loads(artifact.read_bytes())
    evidence['partial'] = False
    artifact.write_text(json.dumps(evidence))
    before = artifact.read_bytes(), progress.read_bytes()
    result = run(env, lambda *args, **kwargs: pytest.fail('must not dispatch'), [])
    assert result['status'] == 'ADVANCED' and result['state'] == 'CANDIDATE_REJECTED'
    assert (artifact.read_bytes(), progress.read_bytes()) == before


def test_signed_zero_economics_refused_and_report_not_verified(env, monkeypatch):
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    store = env[2]
    store._conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?',
                        (json.dumps({'execution': {'slippage_pct': 0.0}}), 'c'))
    prior = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='prior_wfo',
        verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=1)
    store._conn.execute('INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,gate_result_id) VALUES (?,?,?,?,?,?,?)',
                        ('c', 'd', 'REPLAY_PASSED', 'WFO_PASSED', 1, 'test', prior))
    store._conn.commit()
    wrapper = sys.modules[WrapperRunner.__module__].wrapper
    execute = wrapper.execute
    def modified(args, backtest):
        def child(command):
            result = backtest(command)
            path = Path(command[command.index('--output') + 1], 'metrics.json')
            metrics = json.loads(path.read_bytes())
            metrics['slippage_pct'] = -0.0
            path.write_text(json.dumps(metrics))
            return result
        return execute(args, child)
    monkeypatch.setattr(wrapper, 'execute', modified)
    result = run(env, WrapperRunner(), [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    row = store.list_gate_results('d')[-1]
    assert row['verdict'] == 'ENGINE_ERROR'
    assert 'child economics mismatch: slippage_pct' in json.loads(row['details_json'])['reason']
    panel = next(item for item in build_candidate_status_report(store, campaign_id='c', candidate_id='d').stages
                 if item.gate_id == 'true_wfo')
    assert not panel.integrity_checked
