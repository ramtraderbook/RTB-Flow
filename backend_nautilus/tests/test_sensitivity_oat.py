import hashlib
import json
import subprocess
import sys

import pytest
import yaml

from backend_nautilus.analysis.sensitivity_oat import build_oat_plan, evaluate_oat, OATError

YAML = b'name: sample\nparameters:\n  x: 10\n  y: 3\nother: [a, b]\n'


def test_plan_order_structure_and_hash():
    params = {'x': {'step': 2, 'n_steps': 2}, 'y': {'step': 1, 'n_steps': 2}}
    plan, yamls = build_oat_plan(YAML, params)
    assert [(p['parameter'], p['offset']) for p in plan['points']] == [(None, 0)] + [(p, n) for p in ('x', 'y') for n in (-2, -1, 1, 2)]
    assert build_oat_plan(YAML, params)[0]['plan_sha256'] == plan['plan_sha256']
    for p in plan['points']:
        expected = yaml.safe_load(YAML)
        if p['parameter']:
            expected['parameters'][p['parameter']] = p['value']
        assert yaml.safe_load(yamls[p['point_id']]) == expected
        assert hashlib.sha256(yamls[p['point_id']]).hexdigest() == p['yaml_sha256']


def test_plan_bounds_and_refusals():
    plan, _ = build_oat_plan(YAML, {'x': {'step': 2, 'n_steps': 2, 'min': 8, 'max': 12}})
    assert [p['offset'] for p in plan['points']] == [0, -1, 1]
    with pytest.raises(OATError):
        build_oat_plan(YAML, {'x': {'step': 1}}, max_points=4)
    with pytest.raises(OATError):
        build_oat_plan(YAML, {'missing': {'step': 1}})
    with pytest.raises(OATError):
        build_oat_plan(b'name: x', {})


def make_results(tmp_path, plan, metrics_list):
    results = {}
    for i, (point, overrides) in enumerate(zip(plan['points'], metrics_list)):
        d = tmp_path / str(i)
        d.mkdir(exist_ok=True)
        results[point['point_id']] = str(d)
        if overrides is None:
            continue
        metrics = {'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill', 'strategy_yaml_sha256': point['yaml_sha256'], 'total_trades': 10, 'total_pnl': 100}
        metrics.update(overrides)
        (d / 'metrics.json').write_text(json.dumps(metrics), encoding='utf-8')
    return results


def test_evaluate_valid_and_invalid(tmp_path):
    plan, _ = build_oat_plan(YAML, {'x': {'step': 1, 'n_steps': 4}})
    results = make_results(tmp_path, plan, [{}, {'total_pnl': 50}, {'total_pnl': 49.99}, {'total_trades': 9}, {'result_class': 'SCREENING'}, {'execution_mode': 'compat_fixed_slippage'}, {'strategy_yaml_sha256': 'wrong'}, None, {'total_pnl': -1}])
    report = evaluate_oat(plan, results)
    assert (report['n_neighbours'], report['n_robust'], report['n_invalid']) == (8, 1, 4)
    assert report['robust_fraction'] == 1 / 4
    assert [row['robust'] for row in report['per_point'][1:]] == [True, False, False, False, False, False, False, False]


@pytest.mark.parametrize('baseline', [{'total_pnl': 0}, {'total_pnl': -1}, {'total_trades': 9}])
def test_invalid_baseline_returns_none(tmp_path, baseline):
    plan, _ = build_oat_plan(YAML, {'x': {'step': 1, 'n_steps': 1}})
    results = make_results(tmp_path, plan, [baseline, {}, {}])
    assert evaluate_oat(plan, results)['robust_fraction'] is None


def test_all_invalid_returns_none(tmp_path):
    plan, _ = build_oat_plan(YAML, {'x': {'step': 1, 'n_steps': 1}})
    results = make_results(tmp_path, plan, [{}, None, {'result_class': 'SCREENING'}])
    report = evaluate_oat(plan, results)
    assert report['n_invalid'] == 2
    assert report['robust_fraction'] is None


def test_cli(tmp_path):
    source = tmp_path / 'input.yaml'
    source.write_bytes(YAML)
    params = tmp_path / 'params.json'
    params.write_text(json.dumps({'x': {'step': 1, 'n_steps': 1}}), encoding='utf-8')
    out = tmp_path / 'plan'
    subprocess.run([sys.executable, '-B', 'scripts/run_oat_sensitivity.py', 'plan', '--yaml', str(source), '--params', str(params), '--out', str(out)], check=True)
    plan = json.loads((out / 'plan.json').read_text(encoding='utf-8'))
    for p in plan['points']:
        data = (out / (p['yaml_sha256'] + '.yaml')).read_bytes()
        assert hashlib.sha256(data).hexdigest() == p['yaml_sha256']
    results = make_results(tmp_path, plan, [{}, {}, {}])
    mapping = tmp_path / 'results.json'
    mapping.write_text(json.dumps(results), encoding='utf-8')
    report = tmp_path / 'report.json'
    subprocess.run([sys.executable, '-B', 'scripts/run_oat_sensitivity.py', 'evaluate', '--plan', str(out / 'plan.json'), '--results', str(mapping), '--out', str(report)], check=True)
    assert json.loads(report.read_text(encoding='utf-8'))['robust_fraction'] == 1
