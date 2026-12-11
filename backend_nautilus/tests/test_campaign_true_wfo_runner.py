import asyncio
import hashlib
import json
from pathlib import Path

import pytest

from backend_nautilus.campaign import true_wfo
from backend_nautilus.campaign.true_wfo_runner import run_true_wfo


@pytest.fixture
def harness(tmp_path):
    points = [{'point_id': 'p0000', 'yaml_sha256': 'a' * 64},
              {'point_id': 'p0001', 'yaml_sha256': 'b' * 64}]
    declaration = {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}
    bindings = {'campaign_id': 'c', 'candidate_id': 'd', 'yaml_sha256': 'a' * 64,
                'plan_sha256': 'plan', 'base_yaml_sha256': 'a' * 64, 'shortlist_policy': 'cribado-rank-v2', 'min_trades': 10,
                'economics': {'capital': 1000}, 'initial_capital': 1000, 'engine_provenance': {
                    'indicator_engine': {'selection': 'python', 'artifact_sha256': 'python'},
                    'cache_code_hash': 'hash', 'nautilus_version': 'test'}}
    calls, dispatches, progress = [], [], {}
    state = {'fail': False, 'no_winner': False}

    def seal(name, value):
        data = json.dumps(value).encode()
        path = tmp_path / name
        path.write_bytes(data)
        return str(path), hashlib.sha256(data).hexdigest()

    def artifact(point, window, model):
        suffix = f'{len(calls)}'
        pnl = -1 if state['no_winner'] and window[0] == '2026-01-01' else 10
        metrics = {'total_trades': 10, 'total_pnl': pnl, 'total_pnl_haircut': pnl,
                   'total_pnl_pct_haircut': pnl, 'max_drawdown_abs': 1, 'result_class': 'VALIDATED',
                   'execution_mode': 'nautilus_trade_fill', 'strategy_yaml_sha256': point['yaml_sha256'],
                   'exit_model': model, 'native_open_trades': int(window[0] == '2026-01-01' and (state.get('open_train') == model or (model == 'native_bracket' and state.get('open_point') == point['point_id']))),
                   'date_from': window[0], 'date_to': window[1],
                   'indicator_engine': bindings['engine_provenance']['indicator_engine'],
                   'cache_stats': {'code_hash': bindings['engine_provenance']['cache_code_hash']} }
        if model is None:
            metrics.update(result_class='SCREENING', execution_mode='compat_fixed_slippage',
                           days_requested=10, days_covered=10, days_missing=[])
            if state.get('missing_coverage') and point['point_id'] == 'p0001':
                metrics.update(days_covered=9, days_missing=[window[0]])
            metrics.pop('exit_model')
            metrics.pop('native_open_trades')
        from backend_nautilus.campaign.gates.live_gates import _date_str_to_epoch_ms
        timestamp = _date_str_to_epoch_ms(window[0])
        trades = [{'entry_time': timestamp, 'exit_time': timestamp + 1000, 'pnl_net': 1.0}] * 10
        if state.get('invalid_ledger') and model == 'native_bracket':
            trades[0] = {'entry_time': 0, 'exit_time': 1, 'pnl_net': 1.0}
        tp, th = seal(suffix + 't', trades)
        metrics['companion_sha256'] = {'trades': th}
        mp, mh = seal(suffix + 'm', metrics)
        return {'metrics_path': mp, 'metrics_sha256': mh, 'trades_path': tp, 'trades_sha256': th,
                'strategy': point['yaml_sha256'], 'window': window, 'execution_mode': 'nautilus_trade_fill',
                'exit_model': model}

    async def cribado(point, window):
        calls.append(('cribado', point['point_id'], window))
        if state['fail']:
            raise RuntimeError('spawn failed')
        return artifact(point, window, None)

    async def replay(point, window, model):
        calls.append(('replay', point['point_id'], window, model))
        if state['fail']:
            raise RuntimeError('spawn failed')
        return artifact(point, window, model)

    def record(**kwargs):
        entry = dict(kwargs)
        dispatches.append(entry)
        def finish(outcome):
            assert 'outcome' not in entry
            entry['outcome'] = outcome
        finish.dispatch_id = len(dispatches)
        finish.seal_outputs = lambda hashes: entry.update(output_hashes=hashes)
        return finish

    def invoke(limit=50000):
        bindings['shortlist_policy'] = state.get('policy', 'cribado-rank-v2')
        return asyncio.run(run_true_wfo(plan_points=points, declaration=declaration,
            is_window=['2026-01-01', '2026-04-30'], bindings=bindings, spawn_cribado=cribado,
            spawn_replay=replay, record_dispatch=record, progress=progress, budget_limit_s=limit,
            read_bytes=lambda p: Path(p).read_bytes()))

    def verify(evidence):
        specs = true_wfo.folds('2026-01-01', '2026-04-30', purge_days=1, embargo_days=1)
        expected = {**bindings, 'grid_points': points, 'shortlist_k': 2,
                    'fold_windows': [{'train_window': [s.is_from, s.is_to],
                                      'forward_window': [s.oos_from, s.oos_to]} for s in specs]}
        return true_wfo.verify_stage_evidence(evidence, expected=expected, read_bytes=lambda p: Path(p).read_bytes(), initial_capital=1000)
    return invoke, verify, calls, dispatches, progress, state


def test_stage_binds_selection_trial_count_and_dsr(harness):
    invoke, _, _, dispatches, _, _ = harness
    result = invoke()
    identities = [d['identity_json'] for d in dispatches if d['trial_class'] == 'selection']
    assert result['dsr']['n_trials'] == len(set(identities))
    assert [identity for fold in result['folds'] for identity in fold['selection_identities']] == identities


def test_foreign_base_is_rejected(harness):
    invoke, verify, _, _, _, _ = harness
    result = invoke()
    result['base_yaml_sha256'] = 'f' * 64
    assert not verify(result)[0]


@pytest.mark.parametrize('mutation', ['add', 'remove', 'substitute'])
def test_selection_identity_tampering_is_rejected(harness, mutation):
    invoke, verify, _, _, _, _ = harness
    result = invoke()
    identities = result['folds'][0]['selection_identities']
    if mutation == 'add':
        identities.append('forged')
    elif mutation == 'remove':
        identities.pop()
    else:
        identities[0] = 'forged'
    assert not verify(result)[0]


def test_incomplete_dsr_downgrades_passing_evidence(harness, monkeypatch):
    invoke, verify, _, _, _, _ = harness
    monkeypatch.setattr(true_wfo, 'stage_dsr', lambda returns, n: (None, True, {'n_trials': n, 'n_returns': len(returns), 'dsr': None}))
    result = invoke()
    assert result['verdict'] == 'INCONCLUSIVE'
    assert verify(result) == (True, 'INCONCLUSIVE', '')


def test_dsr_tampering_is_rejected(harness):
    invoke, verify, _, _, _, _ = harness
    result = invoke()
    result['dsr']['n_trials'] += 1
    assert not verify(result)[0]


def test_untrusted_evidence_capital_cannot_change_verdict(harness):
    invoke, verify, _, _, _, _ = harness
    result = invoke()
    baseline = verify(result)
    result['initial_capital'] = 1
    assert verify(result) == baseline == (True, 'PASS', '')


def test_happy_path_and_dispatch_classes(harness):
    invoke, verify, calls, dispatches, _, _ = harness
    result = invoke()
    assert result['verdict'] == 'PASS'
    assert verify(result) == (True, 'PASS', '')
    assert len(calls) == 21
    assert [d['trial_class'] for d in dispatches] == (['selection'] * 4 + ['validation'] * 3) * 3
    assert all(d['stage'] == 'true_wfo' and d['outcome'] == 'PASS' for d in dispatches)
    assert json.loads(dispatches[0]['identity_json']) == {
        'yaml_sha256': 'a' * 64, 'window_from': calls[0][2][0], 'window_to': calls[0][2][1],
        'execution_config': {'capital': 1000.0, 'leverage': 5.0, 'fees_pct': 0.055,
                             'maker_fees_pct': 0.02, 'slippage_pct': 0.01}, 'dispatch_type': 'cribado',
    }


@pytest.mark.parametrize('kind', ['cribado', 'train', 'forward'])
def test_verifier_rejects_rehashed_wrong_metrics_window(harness, kind):
    invoke, verify, _, _, _, _ = harness
    result = invoke()
    fold = result['folds'][0]
    ref = (next(iter(fold['cribado'].values())) if kind == 'cribado' else
           next(iter(fold['train'].values()))['metrics'] if kind == 'train' else
           fold['forward_native']['metrics'])
    path = Path(ref['path'])
    metrics = json.loads(path.read_bytes())
    metrics['date_from'] = '2000-01-01'
    raw = json.dumps(metrics).encode()
    path.write_bytes(raw)
    ref['sha256'] = hashlib.sha256(raw).hexdigest()
    assert verify(result)[0] is False


@pytest.mark.parametrize('kind', ['cribado_engine', 'cribado_hash', 'replay_engine'])
def test_verifier_rejects_foreign_engine_provenance(harness, kind):
    invoke, verify, _, _, _, _ = harness
    result = invoke()
    fold = result['folds'][0]
    ref = (next(iter(fold['cribado'].values())) if kind.startswith('cribado')
           else fold['forward_native']['metrics'])
    path = Path(ref['path'])
    metrics = json.loads(path.read_bytes())
    if kind == 'cribado_hash':
        metrics['cache_stats']['code_hash'] = 'foreign'
    else:
        metrics['indicator_engine']['artifact_sha256'] = 'foreign'
    raw = json.dumps(metrics).encode()
    path.write_bytes(raw)
    ref['sha256'] = hashlib.sha256(raw).hexdigest()
    assert not verify(result)[0]


@pytest.mark.parametrize('mutation', ['digest', 'count', 'outside'])
def test_forward_ledger_integrity(harness, mutation):
    invoke, verify, _, _, _, _ = harness
    result = invoke()
    run = result['folds'][0]['forward_native']
    path = Path(run['metrics']['path'])
    metrics = json.loads(path.read_bytes())
    if mutation == 'digest':
        metrics['companion_sha256']['trades'] = '0' * 64
    elif mutation == 'count':
        metrics['total_trades'] = 11
    else:
        trade_path = Path(run['trades']['path'])
        trades = json.loads(trade_path.read_bytes())
        trades[0]['entry_time'] = 1
        raw = json.dumps(trades).encode()
        trade_path.write_bytes(raw)
        run['trades']['sha256'] = hashlib.sha256(raw).hexdigest()
        metrics['companion_sha256']['trades'] = run['trades']['sha256']
    raw = json.dumps(metrics).encode()
    path.write_bytes(raw)
    run['metrics']['sha256'] = hashlib.sha256(raw).hexdigest()
    assert not verify(result)[0]


def test_native_invalid_point_is_not_selected_and_is_rederived(harness):
    invoke, verify, _, _, _, state = harness
    state['open_point'] = 'p0000'
    result = invoke()
    assert result['verdict'] == 'PASS'
    assert result['folds'][0]['selection']['winner']['point_id'] == 'p0001'
    assert verify(result) == (True, 'PASS', '')
    result['folds'][0]['selection']['winner']['point_id'] = 'p0000'
    assert not verify(result)[0]


@pytest.mark.parametrize('model', ['native_bracket', 'bar_close_heuristic'])
def test_train_open_position_makes_run_inconclusive(harness, model):
    invoke, verify, _, _, _, state = harness
    state['open_train'] = model
    evidence = invoke()
    assert evidence['verdict'] == 'INCONCLUSIVE'
    assert evidence['rule'] == 'true-wfo-v1'
    assert verify(evidence) == (True, 'INCONCLUSIVE', '')
    assert evidence['reason']
    assert 'forward_native' not in evidence['folds'][-1]
    assert 'forward_legacy' not in evidence['folds'][-1]


def test_untrusted_train_ledger_is_engine_error(harness):
    invoke, _, _, _, _, state = harness
    state['invalid_ledger'] = True
    result = invoke()
    assert result['verdict'] == 'ENGINE_ERROR'
    assert result['reason'] == 'trade outside window'


@pytest.mark.parametrize('kind', ['native', 'legacy'])
def test_train_overlong_trade_cannot_verify(harness, kind):
    invoke, verify, _, _, _, _ = harness
    result = invoke()
    fold = result['folds'][0]
    run = next(iter(fold['train'].values())) if kind == 'native' else fold['legacy_train']
    path = Path(run['trades']['path'])
    trades = json.loads(path.read_bytes())
    trades[0]['exit_time'] = trades[0]['entry_time'] + 86400001
    raw = json.dumps(trades).encode()
    path.write_bytes(raw)
    run['trades']['sha256'] = hashlib.sha256(raw).hexdigest()
    metrics_path = Path(run['metrics']['path'])
    metrics = json.loads(metrics_path.read_bytes())
    metrics['companion_sha256']['trades'] = run['trades']['sha256']
    raw_metrics = json.dumps(metrics).encode()
    metrics_path.write_bytes(raw_metrics)
    run['metrics']['sha256'] = hashlib.sha256(raw_metrics).hexdigest()
    assert not verify(result)[0]


@pytest.mark.parametrize('kind', ['native', 'legacy'])
def test_train_open_position_cannot_verify(harness, kind):
    invoke, verify, _, _, _, _ = harness
    result = invoke()
    fold = result['folds'][0]
    run = next(iter(fold['train'].values())) if kind == 'native' else fold['legacy_train']
    path = Path(run['metrics']['path'])
    metrics = json.loads(path.read_bytes())
    metrics['native_open_trades'] = 1
    raw = json.dumps(metrics).encode()
    path.write_bytes(raw)
    run['metrics']['sha256'] = hashlib.sha256(raw).hexdigest()
    assert not verify(result)[0]


def test_budget_estimate_includes_fixed_wfo_overheads():
    # Three folds, two grid screenings, two native train replays, one legacy
    # train replay and two five-day forward replays per fold.
    assert true_wfo.estimate_budget(2, 0.1) == pytest.approx(
        3 * (2 * 20 + 40 * 161 + 5 * 600) * 1.1)


def test_plateau_refuses_incomplete_grid_coverage_before_ranking(harness):
    invoke, verify, calls, dispatches, _, state = harness
    state.update(policy='cribado-plateau-v1', missing_coverage=True)
    result = invoke()
    assert result['verdict'] == 'INCONCLUSIVE'
    assert result['reason'] == 'incomplete cribado coverage'
    assert result['rule'] == 'true-wfo-v1'
    assert verify(result) == (True, 'INCONCLUSIVE', '')
    assert len(result['folds']) == 1 and len(result['folds'][0]['cribado']) == 2
    assert 'forward_native' not in result['folds'][0]
    assert 'forward_legacy' not in result['folds'][0]
    assert [call[0] for call in calls] == ['cribado', 'cribado']
    assert len(dispatches) == 2


def test_budget_refusal_has_no_side_effects(harness):
    invoke, _, calls, dispatches, progress, _ = harness
    assert invoke(1) == {'verdict': 'INCONCLUSIVE', 'reason': 'budget', 'dispatched': 0}
    assert not calls and not dispatches and not progress


def test_no_winner_is_verifiable_failure(harness):
    invoke, verify, _, _, _, state = harness
    state['no_winner'] = True
    result = invoke()
    assert result['verdict'] == 'FAIL'
    assert verify(result) == (True, 'FAIL', '')


def test_resume_skips_verified_steps_and_refuses_tamper(harness):
    invoke, verify, calls, dispatches, progress, _ = harness
    first = invoke()
    count = len(calls)
    resumed = invoke()
    assert resumed == first
    assert [identity for fold in resumed['folds'] for identity in fold['selection_identities']] == [
        d['identity_json'] for d in dispatches if d['trial_class'] == 'selection']
    assert len(calls) == count == len(dispatches)
    ref = next(iter(progress['steps'].values()))['metrics']
    Path(ref['path']).write_bytes(b'changed')
    assert invoke()['verdict'] == 'ENGINE_ERROR'
    assert len(calls) == count
    assert not verify(first)[0]


@pytest.mark.parametrize('field', ['selection', 'artifact_sha256', 'cache_code_hash', 'nautilus_version'])
def test_resume_rejects_changed_engine_identity(harness, field):
    invoke, _, calls, _, progress, _ = harness
    assert invoke()['verdict'] == 'PASS'
    count = len(calls)
    identity = json.loads(progress['identity'])
    provenance = identity['bindings']['engine_provenance']
    if field in ('selection', 'artifact_sha256'):
        provenance['indicator_engine'][field] = 'foreign'
    else:
        provenance[field] = 'foreign'
    progress['identity'] = json.dumps(identity, sort_keys=True, separators=(',', ':'))
    assert invoke()['verdict'] == 'ENGINE_ERROR'
    assert len(calls) == count


def test_spawn_exception_finishes_and_retry(harness):
    invoke, verify, calls, dispatches, progress, state = harness
    state['fail'] = True
    result = invoke()
    assert result == {'verdict': 'ENGINE_ERROR', 'reason': 'spawn failed', 'evidence': None}
    assert dispatches[0]['outcome'] == 'ENGINE_ERROR'
    assert not progress['steps']
    state['fail'] = False
    assert verify(invoke()) == (True, 'PASS', '')
    assert len(calls) == 22
