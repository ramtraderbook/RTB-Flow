"""Independent tests for true-WFO recovery bindings."""
import json
from pathlib import Path
import sys

import pytest

from backend_nautilus.approval import true_wfo_checkpoint as checkpoint
from backend_nautilus.campaign.oat_policy import replay_identity as compute_replay_identity
from backend_nautilus.tests.test_campaign_true_wfo_checkpoint import env, run, WrapperRunner
from backend_nautilus.tests.test_campaign_library_execution import inputs


def test_copied_terminal_evidence_cannot_cross_replay_identity(env, monkeypatch):
    original = checkpoint.apply_gate_result
    def interrupted(*args, **kwargs):
        raise RuntimeError('interrupted')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', interrupted)
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    old_artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    old_progress = old_artifact.with_name('progress.json')
    old_bytes = old_artifact.read_bytes(), old_progress.read_bytes()
    new_dir = env[0] / 'new-checkpoint'
    new_dir.mkdir()
    artifact, progress = new_dir / 'true_wfo.json', new_dir / 'progress.json'
    artifact.write_bytes(old_bytes[0])
    progress.write_bytes(old_bytes[1])
    monkeypatch.setattr(checkpoint, 'work_dir', lambda *args: new_dir)
    monkeypatch.setattr(checkpoint, 'replay_identity', lambda *_: 'new-identity')
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_: 'new-identity')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    count = len(env[2].list_dispatches('c'))
    def no_wrapper(*args, **kwargs):
        pytest.fail('must not dispatch')
    result = run(env, no_wrapper, [])
    assert result['status'] == 'BLOCKED'
    assert 'identity' in result['error'].lower()
    assert (artifact.read_bytes(), progress.read_bytes()) == old_bytes
    assert (old_artifact.read_bytes(), old_progress.read_bytes()) == old_bytes
    assert len(env[2].list_dispatches('c')) == count


def test_relabelled_replay_context_cannot_recover_old_dispatches(env, monkeypatch):
    wrapper = sys.modules[WrapperRunner.__module__].wrapper
    root = env[0] / 'engine-stub'
    (root / 'backend_nautilus').mkdir(parents=True)
    (root / 'scripts').mkdir()
    engine = root / 'backend_nautilus' / 'engine.py'
    engine.write_text('VERSION = 1\n')
    (root / 'scripts' / 'run_backtest_nautilus.py').write_text('# stub\n')
    def current(start, end): return compute_replay_identity(start, end, project_root=root)
    monkeypatch.setattr(checkpoint, 'replay_identity', current)
    monkeypatch.setattr(wrapper, 'replay_identity', current)
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', current)
    original = checkpoint.apply_gate_result
    def interrupted(*args, **kwargs): raise RuntimeError('interrupted')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', interrupted)
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    old = next((env[0] / 'results').rglob('true_wfo.json'))
    old_progress = old.with_name('progress.json')
    engine.write_text('VERSION = 2\n')
    new_identity = current('2026-01-01', '2026-04-30')
    evidence = json.loads(old.read_bytes())
    progress = json.loads(old_progress.read_bytes())
    identity = json.loads(progress['identity'])
    identity['bindings']['replay_identity'] = new_identity
    progress['identity'] = json.dumps(identity, sort_keys=True, separators=(',', ':'), allow_nan=False)
    evidence['replay_identity'] = new_identity
    evidence['progress_identity'] = progress['identity']
    new_dir = env[0] / 'new-checkpoint'
    new_dir.mkdir()
    artifact, new_progress = new_dir / 'true_wfo.json', new_dir / 'progress.json'
    artifact.write_text(json.dumps(evidence))
    new_progress.write_text(json.dumps(progress))
    before = artifact.read_bytes(), new_progress.read_bytes()
    monkeypatch.setattr(checkpoint, 'work_dir', lambda *args: new_dir)
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    count = len(env[2].list_dispatches('c'))
    def no_wrapper(*args, **kwargs): pytest.fail('must not dispatch')
    result = run(env, no_wrapper, [])
    assert result['status'] == 'BLOCKED'
    assert 'identity' in result['error'].lower()
    assert (artifact.read_bytes(), new_progress.read_bytes()) == before
    assert len(env[2].list_dispatches('c')) == count


def test_relabelled_old_outputs_cannot_use_new_dispatch_rows(env, monkeypatch):
    from datetime import date
    from backend_nautilus.approval.optimization_checkpoint import _load_strategy, plan_digest
    from backend_nautilus.analysis.optimization_grid import build_grid_plan
    from backend_nautilus.campaign import oat_policy
    wrapper = sys.modules[WrapperRunner.__module__].wrapper
    source = env[0] / 'stub' / 'scripts' / 'run_backtest_nautilus.py'
    source.parent.mkdir(parents=True)
    source.write_text('# revision one\n')
    def identity(start, end): return compute_replay_identity(start, end, project_root=source.parents[1])
    for module in checkpoint, oat_policy, wrapper:
        monkeypatch.setattr(module, 'replay_identity', identity)
    original_commit = checkpoint.apply_gate_result
    def interrupted(*args, **kwargs): raise RuntimeError('interrupted')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', interrupted)
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    old = next((env[0] / 'results').rglob('true_wfo.json'))
    old_progress = old.with_name('progress.json')
    seal, journal = json.loads(old.read_bytes()), json.loads(old_progress.read_bytes())
    assert seal['verdict'] == 'PASS'
    source.write_text('# revision two\n')
    current = identity('2026-01-01', '2026-04-30')
    execute = wrapper.execute
    def negative_forward(args, backtest):
        def child(command):
            result = backtest(command)
            start, end = [date.fromisoformat(command[command.index(flag) + 1]) for flag in ('--from', '--to')]
            if (end - start).days == 4:
                path = Path(command[command.index('--output') + 1], 'metrics.json')
                metrics = json.loads(path.read_bytes())
                metrics.update(total_pnl_haircut=-10, total_pnl_pct_haircut=-10)
                path.write_text(json.dumps(metrics))
            return result
        return execute(args, child)
    monkeypatch.setattr(wrapper, 'execute', negative_forward)
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    opt, _ = checkpoint.approved_declaration(env[2].get_candidate_full('d'))
    plan, _ = build_grid_plan(Path(env[2].get_candidate_full('d')['yaml_path']).read_bytes(), opt['parameters'], opt['max_points'], load_strategy=_load_strategy)
    digest = plan_digest(plan['plan_sha256'], ('2026-01-01', '2026-04-30'), current, env[2].get_candidate_full('d')['approved_params_sha256'])
    artifact = checkpoint.work_dir(env[0] / 'results', 'c', 'd', digest) / 'true_wfo.json'
    progress = artifact.with_name('progress.json')
    fresh = json.loads(artifact.read_bytes())
    assert fresh['verdict'] == 'FAIL'
    def refs(value):
        for fold in value['folds']:
            yield from fold['cribado'].values()
            for run_result in fold['train'].values(): yield run_result['metrics']
            for key in ('legacy_train', 'forward_native', 'forward_legacy'):
                if key in fold: yield fold[key]['metrics']
    for old_ref, fresh_ref in zip(refs(seal), refs(fresh), strict=True):
        assert old_ref['dispatch_id'] != fresh_ref['dispatch_id']
        old_ref['dispatch_id'] = fresh_ref['dispatch_id']
    binding = json.loads(journal['identity'])
    binding['bindings']['replay_identity'] = current
    journal['identity'] = json.dumps(binding, sort_keys=True, separators=(',', ':'))
    seal.update(replay_identity=current, progress_identity=journal['identity'])
    artifact.write_text(json.dumps(seal))
    progress.write_text(json.dumps(journal))
    before = artifact.read_bytes(), progress.read_bytes()
    rows = [dict(row) for row in env[2].list_dispatches('c')]
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original_commit)
    def no_wrapper(*args, **kwargs): pytest.fail('must not dispatch')
    result = run(env, no_wrapper, [])
    assert result['status'] == 'BLOCKED'
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert [dict(row) for row in env[2].list_dispatches('c')] == rows


def test_unanchored_historical_dispatch_blocks_recovery(env, monkeypatch):
    original = checkpoint.apply_gate_result
    def interrupted(*args, **kwargs): raise RuntimeError('interrupted')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', interrupted)
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    progress = artifact.with_name('progress.json')
    before = artifact.read_bytes(), progress.read_bytes()
    row = env[2].list_dispatches('c')[0]
    identity = json.loads(row['trial_identity'])
    identity.pop('replay_identity')
    env[2]._conn.execute('UPDATE campaign_dispatch_ledger SET trial_identity=? WHERE dispatch_id=?',
                         (json.dumps(identity), row['dispatch_id']))
    count = len(env[2].list_dispatches('c'))
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    def no_wrapper(*args, **kwargs): pytest.fail('must not dispatch')
    result = run(env, no_wrapper, [])
    assert result['status'] == 'BLOCKED' and 'identity' in result['error'].lower()
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert len(env[2].list_dispatches('c')) == count


def test_changed_identity_runs_in_new_directory_preserving_old(env, monkeypatch):
    import sys
    wrapper = sys.modules[WrapperRunner.__module__].wrapper
    original = checkpoint.apply_gate_result
    def interrupted(*args, **kwargs):
        raise RuntimeError('interrupted')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', interrupted)
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    old_artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    old_progress = old_artifact.with_name('progress.json')
    before = old_artifact.read_bytes(), old_progress.read_bytes()
    monkeypatch.setattr(checkpoint, 'replay_identity', lambda *_: 'new-identity')
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_: 'new-identity')
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'new-identity')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    runner = WrapperRunner()
    assert run(env, runner, [])['state'] == 'TRUE_WFO_PASSED'
    assert runner.children > 0
    artifacts = list((env[0] / 'results').rglob('true_wfo.json'))
    assert len(artifacts) == 2
    assert (old_artifact.read_bytes(), old_progress.read_bytes()) == before


@pytest.mark.parametrize('case', ['pass', 'fail', 'owner_alive', 'child_alive'])
def test_library_recovers_after_owner_death_with_real_stage_store(inputs, monkeypatch, case):
    import asyncio
    import hashlib
    import sqlite3
    import sys
    from argparse import Namespace
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign import library
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.search_cost import projection
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.store import CampaignStore
    from backend_nautilus.tests.test_campaign_true_wfo_wrapper import Runner as ChildRunner
    from scripts import run_campaign_true_wfo as wrapper

    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    params = json.dumps({'true_wfo': {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1},
        'optimization': {'parameters': {'exit_config.stop_loss.value': {'step': 0.1, 'n_steps': 1}}, 'max_points': 3, 'shortlist_k': 2}})
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='WFO_PASSED', yaml_sha256=?, params_json=?, approved_params_sha256=?, owner_approval_ts_ms=1", (version, params, compute_params_sha256(params)))
    monkeypatch.setattr(execution, 'verified_dual_wfo', lambda *args: True)
    monkeypatch.setattr(execution, 'run_preflight', lambda *args, **kwargs: {'ok': True, 'items': []})
    monkeypatch.setattr(checkpoint, 'replay_identity', lambda *_: 'identity')
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'identity')
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_: 'identity')
    provenance = {'indicator_engine': {'selection': 'python', 'artifact_sha256': 'python'}, 'cache_code_hash': 'hash', 'nautilus_version': 'test'}
    monkeypatch.setattr(wrapper, 'engine_identity', lambda: provenance)
    monkeypatch.setattr(sys.modules[ChildRunner.__module__], 'wrapper', wrapper)
    monkeypatch.setattr('backend_nautilus.campaign.true_wfo.runtime_engine_provenance', lambda: provenance)
    state = {'owner': 100, 'alive': {100, 200}, 'calls': 0}
    class Probe:
        def current_identity(self): return state['owner'], self.identity(state['owner'])
        def identity(self, pid): return SimpleNamespace(alive=pid in state['alive'], created_at={100: 1000, 101: 1001, 200: 2000}.get(pid))
    monkeypatch.setattr(execution, 'SystemProcessProbe', Probe)
    class Child(ChildRunner):
        def __call__(self, command):
            result = super().__call__(command)
            path = Path(command[command.index('--output') + 1], 'metrics.json')
            metrics = json.loads(path.read_bytes())
            metrics.update(initial_capital=1000, leverage=5, fees_pct=0.055, maker_fees_pct=0.02, slippage_pct=0.01)
            if case == 'fail' and '--use-nautilus-cache' not in command:
                metrics['total_pnl_haircut'] = -10
            path.write_text(json.dumps(metrics))
            return result
    class DyingRunner:
        def __init__(self, **kwargs): pass
        def __call__(self, command, **kwargs):
            state['calls'] += 1
            kwargs['on_spawn'](200)
            get = lambda flag: command[command.index(flag) + 1]
            args = Namespace(**{key.replace('-', '_'): get('--' + key) for key in ('yaml', 'opt-json', 'true-wfo-json', 'is-from', 'is-to', 'out-dir', 'db-path', 'campaign-id', 'candidate-id', 'plan-digest')}, timestamp=int(get('--timestamp')), run_timeout_s=float(get('--run-timeout-s')), capital=None, leverage=None)
            with ThreadPoolExecutor(max_workers=1) as pool:
                code = pool.submit(wrapper.execute, args, Child()).result()
            assert code == 0
            raise RuntimeError('simulated owner death after publication')
    monkeypatch.setattr(execution, 'BoundedSubprocessRunner', DyingRunner)
    inputs.update(run_timeout_s=50000, max_steps=1)
    first = asyncio.run(execution.execute_library(**inputs))
    assert first['status'] == 'BLOCKED'
    artifact = next((inputs['results_root']).rglob('true_wfo.json'))
    progress = artifact.with_name('progress.json')
    before = artifact.read_bytes(), progress.read_bytes()
    runs = StageRunStore(inputs['db_path'], lambda: 0, Probe()).list_runs('d')
    assert runs[-1]['status'] == 'RUNNING'
    state['owner'] = 101
    state['alive'] = {101} | ({100} if case == 'owner_alive' else set()) | ({200} if case == 'child_alive' else set())
    second = asyncio.run(execution.execute_library(**inputs))
    assert state['calls'] == 1
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    if case in ('owner_alive', 'child_alive'):
        assert second['status'] == 'BUSY'
        return
    expected = 'CANDIDATE_REJECTED' if case == 'fail' else 'TRUE_WFO_PASSED'
    assert second['state'] == expected
    with CampaignStore(str(inputs['db_path']), create=False) as store:
        counts = projection(store._conn, 'c')
        assert counts['selection_trials'] == 15
        assert counts['validation_runs'] == (0 if case == 'fail' else 9)
        selection = next(row for row in store.list_dispatches('c') if row['trial_class'] == 'selection')
        for trial_class in ('selection', 'validation'):
            ident = store.record_dispatch_started('c', 'd', 'true_wfo', 'cribado',
                json.dumps({'unstarted': trial_class}), trial_class, 10)
            store.record_dispatch_outcome(ident, 'not_started', 10)
        for _ in range(2):
            ident = store.record_dispatch_started('c', 'd', 'true_wfo', 'cribado',
                selection['trial_identity'], 'selection', 10)
            store.record_dispatch_outcome(ident, 'ENGINE_ERROR', 10)
        assert projection(store._conn, 'c') == counts


@pytest.mark.parametrize('case', ['cross_fold', 'completed_marker', 'negative_complete', 'negative_partial'])
def test_recovery_refuses_forged_fold_and_id_anchors(env, monkeypatch, case):
    from datetime import date
    wrapper = sys.modules[WrapperRunner.__module__].wrapper
    execute = wrapper.execute
    if case in ('cross_fold', 'completed_marker'):
        def altered(args, backtest):
            def child(command):
                result = backtest(command)
                get = lambda flag: command[command.index(flag) + 1]
                if ('--legacy-bar-exits' in command and get('--from') == '2026-01-06'
                        and (date.fromisoformat(get('--to')) - date.fromisoformat(get('--from'))).days == 9):
                    path = Path(get('--output'), 'metrics.json')
                    metrics = json.loads(path.read_bytes())
                    metrics['native_open_trades'] = 1
                    path.write_text(json.dumps(metrics))
                return result
            return execute(args, child)
        monkeypatch.setattr(wrapper, 'execute', altered)
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(incomplete_cribado=case == 'negative_partial'), [])
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    progress = artifact.with_name('progress.json')
    evidence = json.loads(artifact.read_bytes())
    store = env[2]
    if case in ('cross_fold', 'completed_marker'):
        assert evidence['stopped_at'] == {'fold': 1, 'stage': 'legacy_train'}
    if case == 'cross_fold':
        previous, stopped = evidence['folds']
        ref = previous['forward_native']['metrics']
        stopped['started_dispatches'][-2] = {'dispatch_id': ref['dispatch_id'],
                                              'output_hashes': store.get_dispatch_output_hashes(ref['dispatch_id'])}
    elif case == 'completed_marker':
        evidence['folds'][0]['started_dispatches'] = []
    else:
        fold = evidence['folds'][0]
        ref = next(iter(fold['cribado'].values()))
        old = ref['dispatch_id']
        ref['dispatch_id'] = -1
        if case == 'negative_partial':
            next(r for r in fold['started_dispatches'] if r['dispatch_id'] == old)['dispatch_id'] = -1
        store._conn.execute('UPDATE campaign_dispatch_ledger SET dispatch_id=-1 WHERE dispatch_id=?', (old,))
        store._conn.commit()
    artifact.write_text(json.dumps(evidence))
    before = artifact.read_bytes(), progress.read_bytes()
    rows = [dict(row) for row in store.list_dispatches('c')]
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    result = run(env, lambda *args, **kwargs: pytest.fail('must not dispatch'), [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    assert ('identity' if case != 'completed_marker' else 'partial dispatches') in result['error']
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert [dict(row) for row in store.list_dispatches('c')] == rows
    assert not store.list_gate_results('d')


def _interrupted_second_fold_open(env, monkeypatch):
    from datetime import date
    wrapper = sys.modules[WrapperRunner.__module__].wrapper
    execute = wrapper.execute
    def modified(args, backtest):
        def child(command):
            result = backtest(command)
            get = lambda flag: command[command.index(flag) + 1]
            if ('--legacy-bar-exits' in command and get('--from') == '2026-01-06'
                    and (date.fromisoformat(get('--to')) - date.fromisoformat(get('--from'))).days == 9):
                path = Path(get('--output'), 'metrics.json')
                values = json.loads(path.read_bytes())
                values['native_open_trades'] = 1
                path.write_text(json.dumps(values))
            return result
        return execute(args, child)
    monkeypatch.setattr(wrapper, 'execute', modified)
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    return artifact, artifact.with_name('progress.json')


def test_boolean_partial_fold_is_refused(env, monkeypatch):
    artifact, progress = _interrupted_second_fold_open(env, monkeypatch)
    evidence = json.loads(artifact.read_bytes())
    evidence['stopped_at']['fold'] = True
    artifact.write_text(json.dumps(evidence))
    before = artifact.read_bytes(), progress.read_bytes()
    rows = [dict(row) for row in env[2].list_dispatches('c')]
    result = run(env, lambda *args, **kwargs: pytest.fail('must not dispatch'), [])
    assert result == {'status': 'BLOCKED', 'state': 'WFO_PASSED',
                      'error': 'true WFO evidence recovery failed: invalid partial stop'}
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert [dict(row) for row in env[2].list_dispatches('c')] == rows
    assert not env[2].list_gate_results('d')


def test_partial_forward_native_retry_cannot_impersonate_legacy(env, monkeypatch):
    artifact, progress = _interrupted_second_fold_open(env, monkeypatch)
    journal = json.loads(progress.read_bytes())
    native = journal['steps']['forward_native:1']['metrics']['dispatch_id']
    legacy = journal['steps']['forward_legacy:1']['metrics']['dispatch_id']
    artifact.rename(env[0] / 'archived_partial.json')
    del journal['steps']['forward_native:1']
    progress.write_text(json.dumps(journal))
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted')))
    runner = WrapperRunner()
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, runner, [])
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    assert runner.children == 1
    evidence = json.loads(artifact.read_bytes())
    retry = json.loads(progress.read_bytes())['steps']['forward_native:1']['metrics']['dispatch_id']
    assert retry not in (native, legacy)
    store = env[2]
    hashes = store.get_dispatch_output_hashes(native)
    assert hashes == store.get_dispatch_output_hashes(retry)
    assert hashes != store.get_dispatch_output_hashes(legacy)
    next(r for r in evidence['folds'][1]['started_dispatches'] if r['dispatch_id'] == legacy).update(dispatch_id=native, output_hashes=hashes)
    artifact.write_text(json.dumps(evidence))
    before = artifact.read_bytes(), progress.read_bytes()
    rows = [dict(row) for row in store.list_dispatches('c')]
    result = run(env, lambda *args, **kwargs: pytest.fail('must not dispatch'), [])
    assert result == {'status': 'BLOCKED', 'state': 'WFO_PASSED',
                      'error': 'true WFO evidence recovery failed: partial forward identity mismatch'}
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert [dict(row) for row in store.list_dispatches('c')] == rows
    assert not store.list_gate_results('d')


@pytest.mark.parametrize('bad', ['missing_exit_model', 'wrong_exit_model', 'boolean_holding_bound', 'boolean_n_trials'])
def test_invalid_role_or_numeric_field_fails_closed(env, monkeypatch, bad):
    artifact, progress = _interrupted_second_fold_open(env, monkeypatch)
    store = env[2]
    evidence = json.loads(artifact.read_bytes())
    if bad.endswith('exit_model'):
        did = evidence['folds'][0]['forward_native']['metrics']['dispatch_id']
        row = next(row for row in store.list_dispatches('c') if row['dispatch_id'] == did)
        payload = json.loads(row['trial_identity'])
        if bad == 'missing_exit_model':
            del payload['exit_model']
        else:
            payload['exit_model'] = 'legacy_bar_exits'
        store._conn.execute('UPDATE campaign_dispatch_ledger SET trial_identity=? WHERE dispatch_id=?',
                            (json.dumps(payload), did))
        store._conn.commit()
    else:
        if bad == 'boolean_holding_bound':
            evidence['folds'][1]['holding_bound_days'] = True
        else:
            evidence['dsr']['n_trials'] = True
        artifact.write_text(json.dumps(evidence))
    before = artifact.read_bytes(), progress.read_bytes()
    rows = [dict(row) for row in store.list_dispatches('c')]
    result = run(env, lambda *args, **kwargs: pytest.fail('must not dispatch'), [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    assert 'evidence recovery failed' in result['error']
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert [dict(row) for row in store.list_dispatches('c')] == rows
    assert not store.list_gate_results('d')


@pytest.mark.parametrize('bad', [True, 0.0, '0'])
def test_fold_grid_offset_requires_integer(env, monkeypatch, bad):
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    progress = artifact.with_name('progress.json')
    evidence = json.loads(artifact.read_bytes())
    evidence['folds'][1]['points'][0]['offsets'][0] = bad
    artifact.write_text(json.dumps(evidence))
    before = artifact.read_bytes(), progress.read_bytes()
    result = run(env, lambda *args, **kwargs: pytest.fail('must not dispatch'), [])
    assert result == {'status': 'BLOCKED', 'state': 'WFO_PASSED',
                      'error': 'true WFO evidence recovery failed: approved grid mismatch'}
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert not env[2].list_gate_results('d')


@pytest.mark.parametrize('route', [('declaration', 'holding_bound_days'), ('declaration', 'purge_days'),
                                  ('declaration', 'embargo_days'), ('points', 0, 'offsets', 0)])
@pytest.mark.parametrize('kind', ['bool', 'float', 'string'])
def test_progress_identity_numeric_type_is_strict(env, monkeypatch, route, kind):
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    progress = artifact.with_name('progress.json')
    evidence, journal = json.loads(artifact.read_bytes()), json.loads(progress.read_bytes())
    identity = json.loads(journal['identity'])
    target = identity
    for key in route[:-1]:
        target = target[key]
    value = target[route[-1]]
    target[route[-1]] = {'bool': bool(value), 'float': float(value), 'string': str(value)}[kind]
    journal['identity'] = json.dumps(identity, sort_keys=True, separators=(',', ':'))
    evidence['progress_identity'] = journal['identity']
    artifact.write_text(json.dumps(evidence))
    progress.write_text(json.dumps(journal))
    before = artifact.read_bytes(), progress.read_bytes()
    result = run(env, lambda *args, **kwargs: pytest.fail('must not dispatch'), [])
    assert result == {'status': 'BLOCKED', 'state': 'WFO_PASSED',
                      'error': 'true WFO evidence recovery failed: progress identity mismatch'}
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert not env[2].list_gate_results('d')


def test_existing_campaign_dsr_and_cost_are_unchanged(env):
    from backend_nautilus.campaign.reporting import build_candidate_status_report, build_run_report
    store = env[2]
    assert run(env, WrapperRunner(), [])['state'] == 'TRUE_WFO_PASSED'
    panel = next(stage for stage in build_candidate_status_report(store, campaign_id='c', candidate_id='d').stages
                 if stage.gate_id == 'true_wfo')
    assert panel.details['dsr'] == {'n_trials': 15, 'n_returns': 30, 'dsr': 1.0}
    cost = build_run_report(store, campaign_id='c', candidate_id='d').search_cost
    assert (cost['selection_trials'], cost['validation_runs']) == (15, 9)


def test_budget_margin_only_does_not_add_selection_trials(env):
    from backend_nautilus.campaign.search_cost import projection
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.tests.test_campaign_driver import _seed_campaign, _seed_candidate_at
    from backend_nautilus.tests.test_campaign_true_wfo_checkpoint import SOURCE
    store = env[2]
    assert run(env, WrapperRunner(), [])['state'] == 'TRUE_WFO_PASSED'
    before = projection(store._conn, 'c')
    approved = store.get_candidate_full('d')
    params = json.loads(approved['params_json'])
    params['true_wfo']['budget_margin'] = 0.2
    raw = json.dumps(params)
    _seed_campaign(env[1], 'another')
    _seed_candidate_at(env[1], 'another', 'other', 'WFO_PASSED', yaml_sha256=approved['yaml_sha256'],
                       owner_approval_ts_ms=1, approved_params_sha256=compute_params_sha256(raw))
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, yaml_path=? WHERE candidate_id=?',
                        (raw, approved['yaml_path'], 'other'))
    store._conn.commit()
    result = checkpoint.run_checkpoint(store=store, db_path=env[1], campaign_id='another', candidate_id='other',
        config_id='config', config={'version_id': approved['yaml_sha256']}, base_yaml=SOURCE,
        staging_root=env[0] / 'staging', results_root=env[0] / 'results', staged_name='second_candidate',
        runner=WrapperRunner(), timestamp=6, actor='test', preflight=lambda: None,
        claim_run=lambda digest: (None, lambda ok: None), run_timeout_s=50000)
    assert result['state'] == 'TRUE_WFO_PASSED'
    after = projection(store._conn, 'c')
    assert after['selection_trials'] == before['selection_trials'] == 15
    assert after['validation_runs'] == before['validation_runs'] + 9 == 18


def test_fallback_grid_digest_preserves_distinct_replay_trials(env, monkeypatch):
    from backend_nautilus.campaign import oat_policy
    from backend_nautilus.campaign.search_cost import projection
    wrapper = sys.modules[WrapperRunner.__module__].wrapper
    source = env[0] / 'engine-fixture' / 'scripts' / 'run_backtest_nautilus.py'
    source.parent.mkdir(parents=True)
    source.write_text('# engine one\n')
    def identity(start, end):
        return compute_replay_identity(start, end, project_root=source.parents[1])
    for module in checkpoint, oat_policy, wrapper:
        monkeypatch.setattr(module, 'replay_identity', identity)
    execute = wrapper.execute
    def without_digest(args, child):
        args.plan_digest = None
        return execute(args, child)
    monkeypatch.setattr(wrapper, 'execute', without_digest)
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    assert (projection(env[2]._conn, 'c')['selection_trials'], projection(env[2]._conn, 'c')['validation_runs']) == (15, 9)
    source.write_text('# engine two\n')
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    counts = projection(env[2]._conn, 'c')
    assert (counts['selection_trials'], counts['validation_runs']) == (30, 18)


@pytest.mark.parametrize('gate,bad', [('replay', False), ('replay', 0.0), ('replay', -0.0),
                                     ('replay', float('nan')), ('wfo', False), ('wfo', 0),
                                     ('wfo', -0.0), ('wfo', float('inf'))])
def test_dual_model_report_numeric_evidence_is_type_strict(monkeypatch, gate, bad):
    from backend_nautilus.campaign import reporting
    from backend_nautilus.campaign.contracts import Verdict
    from backend_nautilus.campaign.errors import ReportIntegrityError
    payload = ({'value': 0} if gate == 'replay' else
               {'verdict': 'PASS', 'folds': [{'oos_metrics': {'total_pnl': 0.0}}]})
    monkeypatch.setattr(reporting, '_verify_artifact_hash', lambda **kwargs: json.dumps(payload).encode())
    if gate == 'replay':
        monkeypatch.setattr(reporting, '_replay_evidence', lambda data: {'value': data['value']})
        monkeypatch.setattr(reporting, '_replay_verdict', lambda data: (Verdict.PASS, ''))
        model = {'verdict': 'PASS', 'value': 0}
    else:
        monkeypatch.setattr(reporting, '_wfo_concentration', lambda *args, **kwargs: 0.5)
        monkeypatch.setattr(reporting, '_recompute_verdict', lambda *args, **kwargs: Verdict.PASS)
        model = {'verdict': 'PASS', 'wfo_verdict': 'PASS', 'max_fold_profit_share': 0.9,
                 'folds': [{'oos_metrics': {'total_pnl': 0.0}}], 'max_profitable_fold_share': 0.5}
    models = {'native': model, 'legacy': model}
    reporting._verify_versioned_model_verdicts(gate, models, candidate_id='d')
    if gate == 'replay':
        model['value'] = bad
    else:
        model['folds'][0]['oos_metrics']['total_pnl'] = bad
    with pytest.raises(ReportIntegrityError):
        reporting._verify_versioned_model_verdicts(gate, models, candidate_id='d')


@pytest.mark.parametrize('echo', [True, 1.0, '1'])
def test_replay_report_rejects_noninteger_trade_count_echo(monkeypatch, echo):
    from backend_nautilus.campaign import reporting
    from backend_nautilus.campaign.contracts import Verdict
    from backend_nautilus.campaign.errors import ReportIntegrityError
    monkeypatch.setattr(reporting, '_verify_artifact_hash', lambda **kwargs: b'{"total_trades": 1}')
    monkeypatch.setattr(reporting, '_replay_evidence', lambda data: {})
    monkeypatch.setattr(reporting, '_replay_verdict', lambda data: (Verdict.PASS, ''))
    model = {'verdict': 'PASS', 'min_trades_check': {'total_trades': 1, 'min_trades': 1, 'below_min': False}}
    models = {'native': model, 'legacy': model}
    reporting._verify_versioned_model_verdicts('replay', models, candidate_id='d')
    model['min_trades_check']['total_trades'] = echo
    with pytest.raises(ReportIntegrityError, match='model evidence disagrees'):
        reporting._verify_versioned_model_verdicts('replay', models, candidate_id='d')


@pytest.mark.parametrize('which', ['full_float', 'full_signed_zero', 'partial_boolean', 'nonfinite'])
def test_reports_reject_type_equal_evidence_disagreement(env, monkeypatch, which):
    import hashlib
    from backend_nautilus.campaign.errors import ReportIntegrityError
    from backend_nautilus.campaign.reporting import build_candidate_status_report, build_run_report
    store = env[2]
    prior = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='prior_wfo',
        verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=1)
    store._conn.execute('INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,gate_result_id) VALUES (?,?,?,?,?,?,?)',
                        ('c', 'd', 'REPLAY_PASSED', 'WFO_PASSED', 1, 'test', prior))
    store._conn.commit()
    if which == 'full_signed_zero':
        wrapper = sys.modules[WrapperRunner.__module__].wrapper
        execute = wrapper.execute
        def modified(args, backtest):
            def child(command):
                result = backtest(command)
                if '--use-nautilus-cache' not in command:
                    path = Path(command[command.index('--output') + 1], 'metrics.json')
                    metrics = json.loads(path.read_bytes())
                    metrics['total_pnl_pct_haircut'] = 0.0
                    path.write_text(json.dumps(metrics))
                return result
            return execute(args, child)
        monkeypatch.setattr(wrapper, 'execute', modified)
    run(env, WrapperRunner(incomplete_cribado=which == 'partial_boolean'), [])
    row = store.list_gate_results('d')[-1]
    artifact = Path(row['artifact_path'])
    journal = artifact.with_name('progress.json')
    evidence = json.loads(artifact.read_bytes())
    if which == 'partial_boolean':
        evidence['folds'][0]['holding_bound_days'] = True
    elif which == 'full_float':
        evidence['dsr']['n_trials'] = float(evidence['dsr']['n_trials'])
    elif which == 'nonfinite':
        evidence['dsr']['dsr'] = float('nan')
    else:
        evidence['folds'][1]['forward_native']['sample']['forward_pct'] = -0.0
    artifact.write_text(json.dumps(evidence))
    store._conn.execute('UPDATE campaign_gate_results SET artifact_sha256=? WHERE id=?',
                        (hashlib.sha256(artifact.read_bytes()).hexdigest(), row['id']))
    store._conn.commit()
    before = artifact.read_bytes(), journal.read_bytes()
    for report in (build_candidate_status_report, build_run_report):
        with pytest.raises(ReportIntegrityError, match='invalid true WFO stage artifact'):
            report(store, campaign_id='c', candidate_id='d')
    assert (artifact.read_bytes(), journal.read_bytes()) == before


def test_complete_inconclusive_report_refuses_negative_dispatch_id(env):
    import hashlib
    from backend_nautilus.campaign.errors import ReportIntegrityError
    from backend_nautilus.campaign.reporting import build_candidate_status_report, build_run_report
    store = env[2]
    prior = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='prior_wfo',
        verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=1)
    store._conn.execute('INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,gate_result_id) VALUES (?,?,?,?,?,?,?)',
                        ('c', 'd', 'REPLAY_PASSED', 'WFO_PASSED', 1, 'test', prior))
    store._conn.commit()
    run(env, WrapperRunner(low_forward=True), [])
    row = store.list_gate_results('d')[-1]
    artifact = Path(row['artifact_path'])
    evidence = json.loads(artifact.read_bytes())
    next(iter(evidence['folds'][0]['cribado'].values()))['dispatch_id'] = -1
    artifact.write_text(json.dumps(evidence))
    details = json.loads(row['details_json'])
    details['true_wfo_evidence'] = evidence
    store._conn.execute('UPDATE campaign_gate_results SET details_json=?, artifact_sha256=? WHERE id=?',
                        (json.dumps(details), hashlib.sha256(artifact.read_bytes()).hexdigest(), row['id']))
    store._conn.commit()
    before = artifact.read_bytes(), artifact.with_name('progress.json').read_bytes()
    for report in (build_candidate_status_report, build_run_report):
        with pytest.raises(ReportIntegrityError):
            report(store, campaign_id='c', candidate_id='d')
    assert (artifact.read_bytes(), artifact.with_name('progress.json').read_bytes()) == before
