"""Synthetic subprocess contracts for Campaign's maker Replay lanes."""
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _IS_FROM, _IS_TO, _NOW_MS, _make_driver, _make_store,
    _seed_campaign, _seed_candidate_at, _write_metrics,
)
from backend_nautilus.tests.test_campaign_true_wfo_wrapper import setup as true_wfo_setup
from backend_nautilus.tests.test_wfo_runner import (
    _default_run_fold_kwargs, _fold_spec, _write_synthetic_outputs_matching_argv,
)

MAKER = 'execution:\n  entry_order: limit\n  entry_timeout_seconds: 10\n  tp_order: limit_post_only\n'
TP_ONLY = 'execution:\n  tp_order: limit_post_only\n'
LIMIT_METRICS = {'limit_fill_rule': 'cross', 'limit_entry': {'filled': 1},
                 'limit_execution': {'by_leg': {'tp': {'maker_fill_count': 1}}}}


@pytest.mark.parametrize('maker, shared_exit, legacy_rule, passes', [
    (True, None, 'cross', True), (False, None, None, True),
    (True, 'take_profit_1', 'cross', True), (True, 'stop_loss', 'cross', False),
    (True, None, 'touch', False),
])
def test_dual_replay_argv_and_evidence(tmp_path, maker, shared_exit, legacy_rule, passes):
    from backend_nautilus.campaign.reporting import build_candidate_status_report

    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    strategies = tmp_path / 'strategies'
    strategies.mkdir()
    (strategies / 'momentum_long.yaml').write_text('name: momentum_long\n' + (MAKER if maker else ''))

    def output(model):
        def write():
            target = tmp_path / model
            blobs = {name: json.dumps([model, name]).encode() for name in ('equity', 'trades')}
            if shared_exit:
                blobs = {'equity': b'[]', 'trades': json.dumps([{'exit_reason': shared_exit}]).encode()}
            diagnostics = dict(LIMIT_METRICS) if maker else {}
            if maker and model == 'bar_close_heuristic':
                diagnostics['limit_fill_rule'] = legacy_rule
            _write_metrics(target, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                                    'result_class': 'VALIDATED', 'exit_model': model,
                                    'companion_sha256': {k: hashlib.sha256(v).hexdigest() for k, v in blobs.items()},
                                    **diagnostics})
            for k, v in blobs.items():
                (target / f'{k}.json').write_bytes(v)
            return str(target), 'done', None
        return write

    jobs = _FakeJobManager([output('native_bracket'), output('bar_close_heuristic')])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, poll_interval_s=0))
    assert result.verdict is (Verdict.PASS if passes else Verdict.ENGINE_ERROR)
    assert store.get_candidate('cand1')['state'] == ('REPLAY_PASSED' if passes else 'CRIBADO_PASSED')
    argv = [call['cmd_args'] for call in jobs.spawn_calls]
    assert len(argv) == 2
    base = ['--strategy', 'momentum_long', '--strategies-dir', str(strategies),
            '--from', _IS_FROM, '--to', _IS_TO]
    for args, legacy in zip(argv, (False, True)):
        assert args == base + (['--limit-fill-rule', 'cross'] if maker else []) + (['--legacy-bar-exits'] if legacy else [])
    if not passes:
        reason = 'duplicates native' if shared_exit else 'both maker Replay lanes must use the Campaign cross fill rule'
        assert reason in result.details['reason']
        return
    stage = next(s for s in build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1').stages
                 if s.gate_id == 'replay')
    if maker:
        for model in ('native', 'legacy'):
            assert all(result.details['exit_models'][model][k] == v for k, v in LIMIT_METRICS.items())
            assert stage.details['maker_by_exit_model'][model] == LIMIT_METRICS
    else:
        assert 'maker_by_exit_model' not in stage.details


@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('maker', [True, False])
def test_fold_child_and_segment_receipt(tmp_path, monkeypatch, legacy, maker):
    from dataclasses import asdict
    from backend_nautilus.analysis.wfo import fold_runner

    strategies = tmp_path / 'strategies'
    strategies.mkdir()
    (strategies / 'momentum_long.yml').write_text('name: momentum_long\n' + (TP_ONLY if maker else ''))
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        _write_synthetic_outputs_matching_argv(argv, extra_metrics=(LIMIT_METRICS if maker else {}).copy())
        return SimpleNamespace(returncode=0, stdout='', stderr='')
    monkeypatch.setattr(fold_runner.subprocess, 'run', run)
    result = fold_runner.run_fold(_fold_spec(), **_default_run_fold_kwargs(
        tmp_path, strategies_dir=str(strategies), legacy_bar_exits=legacy))
    assert len(calls) == 2
    for argv in calls:
        assert ('--legacy-bar-exits' in argv) == legacy
        assert ('--limit-fill-rule' in argv) == maker
        if maker:
            assert argv[argv.index('--limit-fill-rule') + 1] == 'cross'
    for segment in (result.is_metrics, result.oos_metrics):
        if maker:
            assert all(asdict(segment)[k] == v for k, v in LIMIT_METRICS.items())


@pytest.mark.parametrize('maker', [True, False])
def test_latency_child_keeps_symmetric_delay(tmp_path, monkeypatch, maker):
    from scripts import latency_stress_sweep as sweep
    from scripts.run_backtest_nautilus import _parse_args

    (tmp_path / 'probe.yaml').write_text('name: probe\n' + (MAKER if maker else ''))
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(sweep.subprocess, 'run', run)
    args = SimpleNamespace(python='python', strategy='probe', date_from=_IS_FROM, date_to=_IS_TO,
                           native_bracket_exits=False, strategies_dir=str(tmp_path), capital=None, leverage=None)
    sweep._run_cell(args, 80, tmp_path / 'cell')
    assert len(calls) == 1
    parsed = _parse_args(calls[0][2:])
    assert parsed.limit_fill_rule == ('cross' if maker else None)
    assert parsed.legacy_bar_exits and parsed.latency_ms == 80
    assert parsed.insert_latency_ms == parsed.cancel_latency_ms == 0
    details = sweep._cell_view(80, LIMIT_METRICS if maker else {})
    assert {k: details[k] for k in LIMIT_METRICS if k in details} == (LIMIT_METRICS if maker else {})
    good = {**LIMIT_METRICS, 'latency_model_ms': {'base': 80, 'insert': 0, 'cancel': 0}}
    assert sweep._maker_cell_mismatch(args, good) is None
    bad = {**good, 'latency_model_ms': {'base': 80, 'insert': 0, 'cancel': 8}}
    assert sweep._maker_cell_mismatch(args, bad) == (
        'maker latency sweep requires common base latency with zero extra insert/cancel delay' if maker else None
    )


def _maker_screening_receipt(path):
    metrics = json.loads(path.read_bytes())
    metrics.update(execution_ignored='maker', approximate=True, entry_times=[1, 2],
                   days_requested=2, days_covered=2, days_missing=[])
    for key in ('total_trades', 'total_pnl', 'total_pnl_haircut', 'total_pnl_pct_haircut'):
        metrics.pop(key, None)
    if 'initial_capital' in metrics:
        metrics['capital'] = metrics.pop('initial_capital')
    path.write_text(json.dumps(metrics))


def _maker_child(runner, *, preserve_coverage=False):
    def run(argv):
        child = runner(argv)
        if '--use-nautilus-cache' in argv:
            path = Path(argv[argv.index('--output') + 1], 'metrics.json')
            original = json.loads(path.read_bytes())
            _maker_screening_receipt(path)
            if preserve_coverage:
                metrics = json.loads(path.read_bytes())
                metrics.update({k: original[k] for k in ('days_requested', 'days_covered', 'days_missing')})
                path.write_text(json.dumps(metrics))
        return child
    return run


@pytest.mark.parametrize('policy', ['cribado-rank-v2', 'cribado-plateau-v1'])
def test_pre_mint_maker_shortlist_follows_grid_order(tmp_path, monkeypatch, policy):
    from scripts import run_campaign_optimization as wrapper
    from backend_nautilus.tests.test_campaign_optimization_wrapper import Runner, verify

    yaml = tmp_path / 'strategy.yaml'
    yaml.write_text('a: 2\n' + MAKER)
    declaration = {'parameters': {'a': {'step': 1, 'n_steps': 1}}, 'shortlist_k': 2, 'shortlist_policy': policy}
    args = SimpleNamespace(yaml=str(yaml), opt_json=json.dumps(declaration), is_from='2026-01-01', is_to='2026-01-02',
                           out_dir=str(tmp_path / 'out'), capital=1000, leverage=2)
    monkeypatch.setattr(wrapper, 'parse_strategy_dict', lambda x: x)
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'identity')
    child = Runner({'p0000': -1, 'p0001': 5, 'p0002': 100})
    assert wrapper.execute(args, _maker_child(child)) == 0
    assert ['--limit-fill-rule' in argv for argv in child.calls] == [False, False, False, True, True]
    assert all(c[c.index('--limit-fill-rule') + 1] == 'cross' for c in child.calls[-2:])
    artifact = Path(args.out_dir) / 'optimization.json'
    report = json.loads(artifact.read_bytes())
    assert report['shortlist'] == ['p0000', 'p0001']
    assert report['shortlist_reason'] == 'maker_screening_signals_only'
    assert report['winner']['point_id'] == 'p0000'  # Fresh Replay tie, not Cribado's winner.
    assert all(p['cribado']['pnl'] is None and p['cribado']['trades'] is None
               and p['cribado']['signal_count'] == 2 for p in report['points'])
    assert verify(args, declaration)[0] is Verdict.PASS
    report['shortlist_reason'] = 'fake'
    artifact.write_text(json.dumps(report))
    assert verify(args, declaration)[0] is Verdict.INCONCLUSIVE


def test_true_wfo_passes_cross_to_train_and_forward_only(true_wfo_setup):
    from scripts import run_campaign_true_wfo as wrapper
    from backend_nautilus.tests.test_campaign_true_wfo_wrapper import Runner

    yaml = Path(true_wfo_setup.yaml)
    yaml.write_text(yaml.read_text() + MAKER)
    child = Runner()
    assert wrapper.execute(true_wfo_setup, _maker_child(child, preserve_coverage=True)) == 0
    evidence = json.loads((Path(true_wfo_setup.out_dir) / 'true_wfo.json').read_bytes())
    assert evidence['verdict'] == 'PASS'
    for fold in evidence['folds']:
        assert [p['point_id'] for p in fold['points']] == ['p0000', 'p0001']
        assert fold['shortlist_reason'] == 'maker_screening_signals_only'
    replay = [argv for argv in child.calls if '--use-nautilus-cache' not in argv]
    cribado = [argv for argv in child.calls if '--use-nautilus-cache' in argv]
    assert cribado and all('--limit-fill-rule' not in argv for argv in cribado)
    assert len(replay) > 2 and {'--legacy-bar-exits' in argv for argv in replay} == {False, True}
    assert all(argv[argv.index('--limit-fill-rule') + 1] == 'cross' for argv in replay)


def test_cribado_gate_report_and_funnel_use_entry_times(tmp_path):
    from backend_nautilus.campaign.funnel import FunnelStore
    from backend_nautilus.campaign.gates.backtest_gates import CribadoGate
    from backend_nautilus.campaign.gates.base import GateContext
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    from backend_nautilus.tests.test_campaign_driver import _MINTED_HASH

    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    funnel = FunnelStore(db)
    cases = [('quiet', [], Verdict.FAIL), ('bad', [True], Verdict.ENGINE_ERROR),
             ('active', [123, 456], Verdict.PASS)]
    for candidate, times, expected in cases:
        _seed_candidate_at(db, 'camp1', candidate, 'MINTED')
        path = tmp_path / candidate
        _write_metrics(path, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'SCREENING',
                              'execution_ignored': 'maker', 'entry_times': times})
        result = CribadoGate(store).evaluate(GateContext(campaign_id='camp1', candidate_id=candidate,
            strategy_name='momentum_long', results_root=str(tmp_path), now_ms=_NOW_MS,
            minted_yaml_sha256=_MINTED_HASH), results_dir=str(path))
        assert result.verdict is expected
        apply_gate_result(store, result, ts_ms=_NOW_MS)
        if expected is not Verdict.ENGINE_ERROR:
            report = build_candidate_status_report(store, campaign_id='camp1', candidate_id=candidate)
            panel = next(s for s in report.stages if s.gate_id == 'cribado')
            assert panel.details == {'result_class': 'SCREENING', 'signals_present': bool(times),
                                     'signal_count': len(times), 'execution_ignored': 'maker'}
            assert 'total_trades' not in result.details
        else:
            assert store.get_candidate(candidate)['state'] == 'MINTED'
    funnel.open_funnel('camp1', 1)
    funnel.discard('camp1', 'bad', 'bad fake input', _NOW_MS)
    funnel.freeze('camp1', _NOW_MS)
    assert [(m['candidate_id'], m['activity_trades']) for m in funnel.status('camp1')['members']] == [('active', 2)]


@pytest.mark.parametrize('maker', [True, False])
def test_oos_child_requests_cross_only_for_maker(tmp_path, maker):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'LATENCY_PASSED')
    strategies = tmp_path / 'strategies'
    strategies.mkdir()
    (strategies / 'momentum_long.yaml').write_text('name: momentum_long\n' + (MAKER if maker else ''))
    jobs = _FakeJobManager([lambda: (str(tmp_path / 'out'), 'done', None)])
    (tmp_path / 'out').mkdir()
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    assert asyncio.run(driver._spawn_backtest(gate_id='oos', date_from='2026-05-01',
                                              date_to='2026-05-31', poll_interval_s=0)) == (str(tmp_path / 'out'), None)
    assert jobs.spawn_calls[0]['cmd_args'] == [
        '--strategy', 'momentum_long', '--strategies-dir', str(strategies),
        '--from', '2026-05-01', '--to', '2026-05-31',
        *(['--limit-fill-rule', 'cross'] if maker else []),
    ]
