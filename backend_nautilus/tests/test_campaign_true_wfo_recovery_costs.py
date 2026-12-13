"""Compare real search-cost accounting across sealed checkpoint recovery."""
import json
import sqlite3
from pathlib import Path

import pytest

from backend_nautilus.approval import true_wfo_checkpoint as checkpoint
from backend_nautilus.campaign.search_cost import projection
from backend_nautilus.tests.test_campaign_true_wfo_checkpoint import env, run, WrapperRunner


@pytest.mark.parametrize('directory,damage', [('native_bracket', 'missing'), ('bar_close_heuristic', 'tampered')])
def test_partial_recovery_rejects_missing_sealed_forward_trades(env, monkeypatch, directory, damage):
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('interrupt')))
    with pytest.raises(RuntimeError, match='interrupt'):
        run(env, WrapperRunner(open_legacy=True), [])
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    evidence = json.loads(artifact.read_bytes())
    fold = evidence['folds'][-1]
    path = artifact.parent / directory / '_'.join(fold['forward_window']) / fold['selection']['winner']['point_id'] / 'trades.json'
    if damage == 'missing':
        path.unlink()
    else:
        path.write_bytes(b'[]')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    result = run(env, lambda *a, **k: pytest.fail('unexpected redispatch'), [])
    assert result['status'] == 'BLOCKED'
    assert all(row['outcome'] is None for row in env[2].list_dispatches('c'))
    assert not env[2].list_gate_results('d')


@pytest.mark.parametrize('recovery', [False, True])
@pytest.mark.parametrize('partial', [False, True])
@pytest.mark.parametrize('damage', ['tamper', 'delete', 'dispatch'])
def test_final_transaction_rechecks_verified_seals(env, monkeypatch, recovery, partial, damage):
    store = env[2]
    original_apply = checkpoint.apply_gate_result
    if recovery:
        monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('interrupt')))
        with pytest.raises(RuntimeError, match='interrupt'):
            run(env, WrapperRunner(incomplete_cribado=partial), [])
        monkeypatch.setattr(checkpoint, 'apply_gate_result', original_apply)
    method = 'record_gate_evidence_only' if partial else 'apply_gate_evidence_and_transition'
    original_commit = getattr(store, method)
    def interleave(*args, **kwargs):
        artifact = next((env[0] / 'results').rglob('true_wfo.json'))
        evidence = json.loads(artifact.read_bytes())
        fold = evidence['folds'][0]
        path = Path(fold['cribado']['p0000']['path'] if partial else fold['train']['p0000']['trades']['path'])
        if damage == 'tamper':
            path.write_bytes(b'changed synthetic bytes')
        elif damage == 'delete':
            path.unlink()
        else:
            row = store.list_dispatches('c')[0]
            store._conn.execute('UPDATE campaign_dispatch_ledger SET trial_identity=? WHERE dispatch_id=?', ('{}', row['dispatch_id']))
            store._conn.commit()
        return original_commit(*args, **kwargs)
    monkeypatch.setattr(store, method, interleave)
    runner = (lambda *a, **k: pytest.fail('unexpected redispatch')) if recovery else WrapperRunner(incomplete_cribado=partial)
    if recovery:
        result = run(env, runner, [])
        assert result['status'] == 'BLOCKED' and 'evidence recovery failed' in result['error']
    else:
        with pytest.raises((ValueError, OSError)):
            run(env, runner, [])
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'
    assert not store.list_gate_results('d')
    assert all(row['outcome'] is None for row in store.list_dispatches('c'))


@pytest.mark.parametrize('recovery,expected', [(False, 3), (True, 2)])
def test_dsr_does_not_hold_write_lock(env, monkeypatch, recovery, expected):
    from backend_nautilus.campaign import true_wfo
    store = env[2]
    original_apply = checkpoint.apply_gate_result
    if recovery:
        monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('interrupt')))
        with pytest.raises(RuntimeError, match='interrupt'):
            run(env, WrapperRunner(), [])
        monkeypatch.setattr(checkpoint, 'apply_gate_result', original_apply)
    original_dsr = true_wfo.stage_dsr
    calls = []
    def checked(*args, **kwargs):
        calls.append(store._conn.in_transaction)
        other = sqlite3.connect(store._conn.execute('PRAGMA database_list').fetchone()[2], timeout=0)
        try:
            other.execute('BEGIN IMMEDIATE')
            other.rollback()
        finally:
            other.close()
        return original_dsr(*args, **kwargs)
    monkeypatch.setattr(true_wfo, 'stage_dsr', checked)
    runner = (lambda *a, **k: pytest.fail('unexpected redispatch')) if recovery else WrapperRunner()
    assert run(env, runner, [])['status'] == 'ADVANCED'
    assert calls == [False] * expected


@pytest.mark.parametrize('case,options,verdict,counts', [
    ('pass', {}, 'PASS', (15, 9)),
    ('fail', {'pnl': -10}, 'FAIL', (15, 0)),
    ('inconclusive', {'incomplete_cribado': True}, 'INCONCLUSIVE', (3, 0)),
])
def test_recovery_matches_uninterrupted_search_cost(tmp_path, monkeypatch, case, options, verdict, counts):
    original = checkpoint.apply_gate_result
    observations = []
    for route in ('uninterrupted', 'recovered'):
        root = tmp_path / route
        root.mkdir()
        fixture = env.__wrapped__(root, monkeypatch)
        context = next(fixture)
        store = context[2]
        captured = {}

        def before_commit(*args, **kwargs):
            captured['before'] = projection(store._conn, 'c')
            captured['ids'] = {row['dispatch_id'] for row in store.list_dispatches('c')}
            assert all(row['outcome'] is None for row in store.list_dispatches('c'))
            if route == 'recovered':
                raise RuntimeError('interrupt before acceptance')
            return original(*args, **kwargs)

        monkeypatch.setattr(checkpoint, 'apply_gate_result', before_commit)
        if route == 'recovered':
            with pytest.raises(RuntimeError, match='interrupt before acceptance'):
                run(context, WrapperRunner(**options), [])
            assert not store.list_gate_results('d')
            monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
            result = run(context, lambda *args, **kwargs: pytest.fail('unexpected redispatch'), [])
        else:
            result = run(context, WrapperRunner(**options), [])
        rows = store.list_dispatches('c')
        assert {row['dispatch_id'] for row in rows} == captured['ids']
        assert all(row['stage'] == 'true_wfo' and row['outcome'] == 'PASS' for row in rows)
        assert store.list_gate_results('d')[-1]['verdict'] == verdict
        assert result['status'] == ('BLOCKED' if verdict == 'INCONCLUSIVE' else 'ADVANCED')
        after = projection(store._conn, 'c')
        assert (after['selection_trials'], after['validation_runs']) == counts
        assert (captured['before']['selection_trials'], captured['before']['validation_runs']) == counts
        evidence = json.loads(store.list_gate_results('d')[-1]['details_json'])['true_wfo_evidence']
        dsr = evidence.get('dsr')
        if dsr is not None:
            assert dsr['n_trials'] == counts[0]
        observations.append((captured['before'], after, dsr, captured['ids']))
        with pytest.raises(StopIteration):
            next(fixture)
    assert observations[0] == observations[1]
