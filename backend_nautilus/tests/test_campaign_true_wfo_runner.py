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
                'plan_sha256': 'plan', 'shortlist_policy': 'cribado-rank-v2', 'min_trades': 10,
                'economics': {'capital': 1000}}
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
                   'exit_model': model, 'native_open_trades': 0}
        mp, mh = seal(suffix + 'm', metrics)
        tp, th = seal(suffix + 't', [])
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
        return finish

    def invoke(limit=20000):
        return asyncio.run(run_true_wfo(plan_points=points, declaration=declaration,
            is_window=['2026-01-01', '2026-04-30'], bindings=bindings, spawn_cribado=cribado,
            spawn_replay=replay, record_dispatch=record, progress=progress, budget_limit_s=limit,
            read_bytes=lambda p: Path(p).read_bytes()))

    def verify(evidence):
        specs = true_wfo.folds('2026-01-01', '2026-04-30', purge_days=1, embargo_days=1)
        expected = {**bindings, 'grid_points': points, 'shortlist_k': 2,
                    'fold_windows': [{'train_window': [s.is_from, s.is_to],
                                      'forward_window': [s.oos_from, s.oos_to]} for s in specs]}
        return true_wfo.verify_stage_evidence(evidence, expected=expected, read_bytes=lambda p: Path(p).read_bytes())
    return invoke, verify, calls, dispatches, progress, state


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
        'execution_config': {'capital': 1000.0, 'maker_fees_pct': 0.02},
    }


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
    assert invoke() == first
    assert len(calls) == count == len(dispatches)
    ref = next(iter(progress['steps'].values()))['metrics']
    Path(ref['path']).write_bytes(b'changed')
    assert invoke()['verdict'] == 'ENGINE_ERROR'
    assert len(calls) == count
    assert not verify(first)[0]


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
