import hashlib
import json

import pytest

from backend_nautilus.analysis.optimization_grid import build_grid_plan
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.optimization_policy import (validate_declaration, prefilter, shortlist, objective, select_winner, verdict, verify_optimization_artifact)


def replay(pnl=10, trades=10, dd=2):
    return {'total_trades': trades, 'total_pnl_haircut': pnl, 'max_drawdown_abs': dd, 'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill', 'initial_capital': 500.0, 'leverage': 5, 'fees_pct': 0.055, 'maker_fees_pct': 0.02, 'slippage_pct': 0.01}


def test_declaration():
    assert validate_declaration({'parameters': {}}) == {'parameters': {}, 'max_points': 100, 'shortlist_k': 3, 'min_trades': 10}
    for bad in ({'parameters': {}, 'other': 1}, {'parameters': {}, 'max_points': 2001}, {'parameters': {}, 'shortlist_k': 4}, {'parameters': {}, 'min_trades': -1}, {'parameters': {'a': {'step': 1, 'n_steps': 1, 'oops': 1}}}):
        with pytest.raises(ValueError):
            validate_declaration(bad)


def test_selection_and_verdict():
    assert prefilter({'total_trades': 10, 'total_pnl_haircut': 1}, 10)
    assert prefilter({'total_trades': 10, 'total_pnl': 1}, 10)
    assert not prefilter({'total_trades': 10, 'total_pnl': -1}, 10)
    assert not prefilter({'total_trades': 10, 'total_pnl': 1, 'total_pnl_haircut': -1}, 10)
    assert objective({**replay(), 'total_pnl': 10, 'total_pnl_haircut': None}) is None
    assert not prefilter({'total_trades': 9, 'total_pnl_haircut': 1}, 10)
    assert not prefilter({'total_trades': 10, 'total_pnl_haircut': 0}, 10)
    assert not prefilter({}, 10)
    points = [{'point_id': f'p000{i}'} for i in range(5)]
    # Base always replayed; remaining slots go to the best Cribado survivors (ties: grid order).
    assert shortlist(points, {'p0000': 1, 'p0001': 5, 'p0002': 50, 'p0003': 20, 'p0004': 20}, 3) == ['p0000', 'p0002', 'p0003']
    assert shortlist(points, {'p0001': 5, 'p0003': 20, 'p0004': 20}, 3) == ['p0000', 'p0003', 'p0004']
    assert shortlist(points, {}, 3) == ['p0000']
    assert shortlist(points, {'p0004': 99}, 1) == ['p0000']
    assert shortlist(points, {'p0004': 99, 'p0001': 1}, 2) == ['p0000', 'p0004']
    assert objective(replay(), 10) == 5
    for m in (replay(dd=0), replay(pnl=0), replay(trades=9), replay(dd=float('inf')), dict(replay(), execution_mode='compat_fixed_slippage')):
        assert objective(m, 10) is None
    assert select_winner(points, {'p0000': replay(), 'p0001': replay()}, 10)['point_id'] == 'p0000'
    assert verdict(points[:2], {'p0000': replay(), 'p0001': replay()}, 10) == Verdict.PASS
    assert verdict(points[:2], {'p0000': replay(-1), 'p0001': replay(0)}, 10) == Verdict.FAIL
    assert verdict(points[:2], {'p0000': replay(-1)}, 10) == Verdict.INCONCLUSIVE
    assert verdict(points[:2], {'p0000': replay(-1), 'p0001': replay(-1, trades=9)}, 10) == Verdict.FAIL  # fully measured: losing or too little activity (JD-B-203 follow-up)
    assert verdict(points[:2], {'p0000': replay(-1), 'p0001': dict(replay(-1), result_class='INVALID')}, 10) == Verdict.INCONCLUSIVE
    assert not prefilter({'total_trades': True, 'total_pnl_haircut': 1}, 10)
    assert objective(replay(pnl=float('nan')), 10) is None


def test_artifact_rederivation_and_tampering(tmp_path):
    source = b'a: 2\n'
    declaration = {'parameters': {'a': {'step': 1, 'n_steps': 1}}}
    load = lambda x: x
    plan, _ = build_grid_plan(source, declaration['parameters'], 100, load_strategy=load)
    points = []
    for p in plan['points']:
        point = dict(point_id=p['point_id'], yaml_sha256=p['yaml_sha256'])
        for stage in ('cribado', 'replay'):
            directory = tmp_path / p['point_id'] / stage
            directory.mkdir(parents=True)
            metric = replay() | {'strategy_yaml_sha256': p['yaml_sha256'], 'date_from': '2026-01-01', 'date_to': '2026-01-02'}
            if stage == 'cribado':
                metric['execution_mode'] = 'compat_fixed_slippage'
                metric['total_pnl'] = metric.pop('total_pnl_haircut')
            data = json.dumps(metric).encode()
            (directory / 'metrics.json').write_bytes(data)
            point[stage] = {'result_dir': str(directory), 'metrics_sha256': hashlib.sha256(data).hexdigest(), 'trades': 10, 'pnl': 10}
            point[stage].update({'kept': True} if stage == 'cribado' else {'max_drawdown_abs': 2, 'objective': 5, 'selectable': True})
        points.append(point)
    artifact = {'status': 'complete', 'plan_sha256': plan['plan_sha256'], 'base_yaml_sha256': hashlib.sha256(source).hexdigest(), 'replay_identity': 'id', 'thresholds': validate_declaration(declaration), 'points': points, 'shortlist': [p['point_id'] for p in points], 'winner': {'point_id': 'p0000', 'yaml_sha256': points[0]['yaml_sha256'], 'objective': 5}, 'verdict': 'PASS'}
    path = tmp_path / 'optimization.json'
    def check():
        path.write_text(json.dumps(artifact))
        return verify_optimization_artifact(path, source, declaration, load, ('2026-01-01', '2026-01-02'), 'id')
    assert check()[0] == Verdict.PASS
    assert verify_optimization_artifact(path, source, declaration, load, ('2026-01-01', '2026-01-02'), 'other')[0] == Verdict.INCONCLUSIVE
    assert verify_optimization_artifact(path, source, declaration, load, ('2026-01-01', '2026-01-03'), 'id')[0] == Verdict.INCONCLUSIVE
    artifact['plan_sha256'] = 'wrong'
    assert check()[0] == Verdict.INCONCLUSIVE
    artifact['plan_sha256'] = plan['plan_sha256']
    artifact['base_yaml_sha256'] = 'wrong'
    assert check()[0] == Verdict.INCONCLUSIVE
    artifact['base_yaml_sha256'] = hashlib.sha256(source).hexdigest()
    artifact['points'][0]['replay']['metrics_sha256'] = 'wrong'
    assert check()[0] == Verdict.INCONCLUSIVE
    artifact['points'][0]['replay']['metrics_sha256'] = hashlib.sha256((tmp_path / 'p0000' / 'replay' / 'metrics.json').read_bytes()).hexdigest()
    artifact['verdict'] = 'FAIL'
    assert check()[0] == Verdict.INCONCLUSIVE
    artifact['verdict'] = 'PASS'
    artifact['thresholds']['min_trades'] = 11
    assert check()[0] == Verdict.INCONCLUSIVE
    artifact['thresholds']['min_trades'] = 10
    artifact['points'][0]['replay']['objective'] = 6
    assert check()[0] == Verdict.INCONCLUSIVE
    artifact['points'][0]['replay']['objective'] = 5
    artifact['winner']['point_id'] = 'p0001'
    assert check()[0] == Verdict.INCONCLUSIVE
    artifact['winner']['point_id'] = 'p0000'
    artifact['shortlist'].reverse()
    assert check()[0] == Verdict.INCONCLUSIVE
    artifact['shortlist'].reverse()
    artifact['points'][0]['cribado']['kept'] = False
    assert check()[0] == Verdict.INCONCLUSIVE
    artifact['points'][0]['cribado']['kept'] = True
    (tmp_path / 'p0000' / 'cribado' / 'metrics.json').write_text('{}')
    assert check()[0] == Verdict.INCONCLUSIVE


def test_legacy_artifact_without_policy_uses_grid_order_rule():
    from backend_nautilus.campaign.optimization_policy import shortlist_grid_order_v1, SHORTLIST_POLICY
    points = [{'point_id': f'p000{i}'} for i in range(3)]
    assert shortlist_grid_order_v1(points, {'p0001', 'p0002'}, 2) == ['p0001', 'p0002']
    assert SHORTLIST_POLICY == 'cribado-rank-v2'


def test_fully_measured_low_activity_base_and_losing_neighbours_fail():
    points = [{'point_id': 'p0000'}, {'point_id': 'p0001'}]
    assert verdict(points, {'p0000': replay(5, trades=3), 'p0001': replay(-1)}, 10) == Verdict.FAIL
    assert verdict(points, {'p0000': replay(5, trades=3)}, 10) == Verdict.INCONCLUSIVE


def test_shortlist_k_must_allow_a_neighbour():
    import pytest
    with pytest.raises(ValueError):
        validate_declaration({'parameters': {'a': {'step': 1, 'n_steps': 1}}, 'shortlist_k': 1}, for_approval=True)
    # Recorded evidence approved with k=1 stays verifiable (JD-A-201 round 2).
    assert validate_declaration({'parameters': {'a': {'step': 1, 'n_steps': 1}}, 'shortlist_k': 1})['shortlist_k'] == 1
