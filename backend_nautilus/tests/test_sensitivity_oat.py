import hashlib
import json
import subprocess
import sys

import pytest
import yaml

from dataclasses import asdict

from backend_nautilus.analysis.sensitivity_oat import build_oat_plan as _build_oat_plan, evaluate_oat, OATError
from backend_nautilus.signals.strategy_loader import parse_strategy_dict


def _load(data):
    return asdict(parse_strategy_dict(data))


def build_oat_plan(yaml_bytes, parameters, max_points=50):
    return _build_oat_plan(yaml_bytes, parameters, max_points, load_strategy=_load)


def test_load_strategy_is_required():
    with pytest.raises(TypeError):
        _build_oat_plan(YAML, {'cooldown_seconds': {'step': 1, 'n_steps': 1}})
    with pytest.raises(OATError):
        _build_oat_plan(YAML, {'cooldown_seconds': {'step': 1, 'n_steps': 1}}, load_strategy=None)

YAML = b'name: sample\ncooldown_seconds: 10\nmax_daily_trades: 3\nother: [a, b]\n'


def test_plan_order_structure_and_hash():
    params = {'cooldown_seconds': {'step': 2, 'n_steps': 2}, 'max_daily_trades': {'step': 1, 'n_steps': 2}}
    plan, yamls = build_oat_plan(YAML, params)
    assert [(p['parameter'], p['offset']) for p in plan['points']] == [(None, 0)] + [(p, n) for p in ('cooldown_seconds', 'max_daily_trades') for n in (-2, -1, 1, 2)]
    assert build_oat_plan(YAML, params)[0]['plan_sha256'] == plan['plan_sha256']
    for p in plan['points']:
        expected = yaml.safe_load(YAML)
        if p['parameter']:
            expected[p['parameter']] = p['value']
        assert yaml.safe_load(yamls[p['point_id']]) == expected
        assert hashlib.sha256(yamls[p['point_id']]).hexdigest() == p['yaml_sha256']


def test_plan_bounds_and_refusals():
    with pytest.raises(OATError):
        build_oat_plan(YAML, {'cooldown_seconds': {'step': 2, 'n_steps': 2, 'min': 8, 'max': 12}})
    with pytest.raises(OATError):
        build_oat_plan(YAML, {'cooldown_seconds': {'step': 1}}, max_points=4)
    with pytest.raises(OATError):
        build_oat_plan(YAML, {'missing': {'step': 1}})
    with pytest.raises(OATError):
        build_oat_plan(b'name: x', {'name': {'step': 1}})


def make_results(tmp_path, plan, metrics_list):
    results = {}
    for i, (point, overrides) in enumerate(zip(plan['points'], metrics_list)):
        d = tmp_path / str(i)
        d.mkdir(exist_ok=True)
        results[point['point_id']] = str(d)
        if overrides is None:
            continue
        metrics = {'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill', 'strategy_yaml_sha256': point['yaml_sha256'], 'total_trades': 10, 'total_pnl': 100, 'total_pnl_haircut': 100, 'date_from': '2026-02-01', 'date_to': '2026-02-28', 'initial_capital': 1000, 'leverage': 5, 'fees_pct': .05, 'maker_fees_pct': .02, 'slippage_pct': .01}
        metrics.update(overrides)
        (d / 'metrics.json').write_text(json.dumps(metrics), encoding='utf-8')
    return results


def test_evaluate_valid_and_invalid(tmp_path):
    plan, _ = build_oat_plan(YAML, {'cooldown_seconds': {'step': 1, 'n_steps': 4}})
    results = make_results(tmp_path, plan, [{}, {'total_pnl_haircut': 50}, {'total_pnl_haircut': 49.99}, {'total_trades': 9}, {'result_class': 'SCREENING'}, {'execution_mode': 'compat_fixed_slippage'}, {'strategy_yaml_sha256': 'wrong'}, None, {'total_pnl_haircut': -1}])
    report = evaluate_oat(plan, results)
    assert (report['n_neighbours'], report['n_robust'], report['n_invalid']) == (8, 1, 4)
    assert report['robust_fraction'] == 1 / 8
    assert [row['robust'] for row in report['per_point'][1:]] == [True, False, False, False, False, False, False, False]


@pytest.mark.parametrize('baseline', [{'total_pnl_haircut': 0}, {'total_pnl_haircut': -1}, {'total_trades': 9}])
def test_invalid_baseline_returns_none(tmp_path, baseline):
    plan, _ = build_oat_plan(YAML, {'cooldown_seconds': {'step': 1, 'n_steps': 1}})
    results = make_results(tmp_path, plan, [baseline, {}, {}])
    assert evaluate_oat(plan, results)['robust_fraction'] is None


def test_all_invalid_returns_none(tmp_path):
    plan, _ = build_oat_plan(YAML, {'cooldown_seconds': {'step': 1, 'n_steps': 1}})
    results = make_results(tmp_path, plan, [{}, None, {'result_class': 'SCREENING'}])
    report = evaluate_oat(plan, results)
    assert report['n_invalid'] == 2
    assert report['robust_fraction'] == 0


def test_cli(tmp_path):
    source = tmp_path / 'input.yaml'
    source.write_bytes(YAML)
    params = tmp_path / 'params.json'
    params.write_text(json.dumps({'cooldown_seconds': {'step': 1, 'n_steps': 1}}), encoding='utf-8')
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


@pytest.mark.parametrize('path,step,point_id', [
    ('parameters.cooldown_seconds', 1, 'p0001'),
    ('take_profit.value', 1e-17, 'p0001'),
    ('exit_config.tp1_close_pct', 1, 'p0002'),
])
def test_neighbour_must_change_loaded_strategy(path, step, point_id):
    from pathlib import Path
    source = yaml.safe_load(Path('backend/signals/strategies/momentum_absorption_long.yaml').read_bytes())
    source['parameters'] = {'cooldown_seconds': 300}
    source['exit_config']['tp1_close_pct'] = 100
    message = f'neighbour {point_id} is identical to baseline after loading: path not read by the strategy loader, value clamped, or step below resolution'
    with pytest.raises(OATError, match='^' + message + '$'):
        build_oat_plan(yaml.safe_dump(source).encode(), {path: {'step': step, 'n_steps': 1}})


def test_jd001_real_loader():
    from pathlib import Path
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    data = Path('backend/signals/strategies/momentum_long.yaml').read_bytes()
    plan, files = build_oat_plan(data, {'cooldown_seconds': {'step': 1, 'n_steps': 1}})
    base = yaml.safe_load(data)
    for point in plan['points'][1:]:
        variant = yaml.safe_load(files[point['point_id']])
        assert parse_strategy_dict(variant).cooldown_seconds == point['value']
        variant['cooldown_seconds'] = base['cooldown_seconds']
        assert variant == base

@pytest.mark.parametrize('filename,path,step,expected', [
    ('momentum_absorption_long.yaml', 'take_profit.value', 1, [0.5, 2.5]),
    ('momentum_absorption_short.yaml', 'stop_loss.value', 0.1, [0.55, 0.75]),
    ('cvd_divergence_reversal_long.yaml', 'required_conditions.1.value', 0.1, [0.45, 0.65]),
])
def test_real_loader_preserves_base_precision(filename, path, step, expected):
    from pathlib import Path
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict

    data = (Path('backend/signals/strategies') / filename).read_bytes()
    plan, files = build_oat_plan(data, {path: {'step': step, 'n_steps': 1}})
    values = []
    for point in plan['points'][1:]:
        strategy = parse_strategy_dict(yaml.safe_load(files[point['point_id']]))
        node = strategy
        for segment in path.split('.'):
            node = node[int(segment)] if isinstance(node, list) else getattr(node, segment)
        values.append(node)
    assert values == expected


def test_nested_list_and_hyphenated_key_paths():
    source = b'a: [[1, 2]]\nmy-key: [{v: 3}]\n'
    for path in ('a.0.1', 'my-key.0.v', 'my-key.0.missing'):
        with pytest.raises(OATError):
            build_oat_plan(source, {path: {'step': 1, 'n_steps': 1}})


def test_jd004_haircut(tmp_path):
    plan, _ = build_oat_plan(YAML, {'cooldown_seconds': {'step': 1, 'n_steps': 1}})
    results = make_results(tmp_path, plan, [{'total_pnl_haircut': 80}, {'total_pnl_haircut': -1}, {'total_pnl_haircut': -1}])
    assert evaluate_oat(plan, results)['robust_fraction'] == 0

def test_jd005_context(tmp_path):
    plan, _ = build_oat_plan(YAML, {'cooldown_seconds': {'step': 1, 'n_steps': 1}})
    common = {'total_pnl_haircut': 100, 'date_from': '2026-02-01', 'date_to': '2026-02-28', 'initial_capital': 1000, 'leverage': 5, 'fees_pct': .05, 'maker_fees_pct': .02, 'slippage_pct': .01}
    different = {**common, 'date_from': '2026-09-01', 'initial_capital': 100000}
    results = make_results(tmp_path, plan, [common, different, different])
    report = evaluate_oat(plan, results)
    assert (report['robust_fraction'], report['n_invalid']) == (0, 2)


def test_paths_precision_and_refusals():
    source = b'''exit_config:
  trailing_pct: 0.3
required_conditions:
  - {module: orderflow, indicator: delta, operator: '>', value: 10, description: test}
'''
    plan, files = build_oat_plan(source, {'exit_config.trailing_pct': {'step': 0.1, 'n_steps': 1}, 'required_conditions.0.value': {'step': 1, 'n_steps': 1}})
    assert [p['value'] for p in plan['points'][1:]] == [0.2, 0.4, 9, 11]
    assert yaml.safe_load(files['p0003'])['required_conditions'][0]['value'] == 9
    for path, step in [('required_conditions.0.value', 1.0), ('required_conditions.1.value', 1), ('exit_config', 1)]:
        with pytest.raises(OATError):
            build_oat_plan(source, {path: {'step': step}})

@pytest.mark.parametrize('field', ['date_from', 'date_to', 'initial_capital', 'leverage', 'fees_pct', 'maker_fees_pct', 'slippage_pct', 'total_pnl_haircut'])
def test_missing_or_mismatched_context(tmp_path, field):
    plan, _ = build_oat_plan(YAML, {'cooldown_seconds': {'step': 1, 'n_steps': 1}})
    results = make_results(tmp_path, plan, [{}, {field: None}, {}])
    report = evaluate_oat(plan, results)
    assert report['n_invalid'] == 1
    assert report['robust_fraction'] == .5
