"""Behavioural contracts for the opt-in plateau shortlist."""
import json
from pathlib import Path

import pytest

from backend_nautilus.campaign.optimization_policy import validate_declaration, select_winner
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.tests.test_campaign_optimization_wrapper import Runner, setup, verify
from backend_nautilus.tests.test_campaign_optimization_integration import opt_env, _opt_store, _run, _Child
from scripts import run_campaign_optimization as wrapper


@pytest.mark.parametrize('missing,covered', [(['2026-01-02'], 2), ([], 1), (None, 2)])
def test_plateau_coverage_fails_closed(missing, covered):
    from backend_nautilus.campaign.optimization_policy import complete_cribado
    metrics = {'result_class': 'SCREENING', 'days_requested': 2, 'days_covered': covered, 'days_missing': missing}
    assert not complete_cribado(metrics, '2026-01-01', '2026-01-02')
    metrics.update(days_missing=[], days_covered=2)
    assert complete_cribado(metrics, '2026-01-01', '2026-01-02')


@pytest.mark.parametrize('start,end,days', [
    ('2026-01-01', '2026-01-01', 1),
    ('2026-01-31', '2026-02-01', 2),
    ('2025-12-31', '2026-01-01', 2),
    ('2024-02-28', '2024-03-01', 3),
    ('1900-02-28', '1900-03-01', 2),
    ('2000-02-28', '2000-03-01', 3),
])
def test_coverage_calendar_boundaries(start, end, days):
    from backend_nautilus.campaign.optimization_policy import complete_cribado
    metrics = {'result_class': 'SCREENING', 'days_requested': days, 'days_covered': days, 'days_missing': []}
    assert complete_cribado(metrics, start, end)
    metrics['days_requested'] += 1
    assert not complete_cribado(metrics, start, end)


@pytest.mark.parametrize('start,end', [
    ('2026-1-01', '2026-01-01'), ('20260101', '2026-01-01'),
    ('2026-02-29', '2026-03-01'), ('0000-01-01', '0001-01-01'),
    ('2026-13-01', '2026-01-01'), ('2026-01-00', '2026-01-01'),
    ('2026-01-02', '2026-01-01'), (None, '2026-01-01'),
    ('２０２６-01-01', '2026-01-01'),
])
def test_coverage_invalid_dates_fail_closed(start, end):
    from backend_nautilus.campaign.optimization_policy import complete_cribado
    metrics = {'result_class': 'SCREENING', 'days_requested': 1, 'days_covered': 1, 'days_missing': []}
    assert not complete_cribado(metrics, start, end)


def test_plateau_declaration_is_accepted():
    declaration = {'parameters': {}, 'shortlist_policy': 'cribado-plateau-v1'}
    assert validate_declaration(declaration, for_approval=True)['shortlist_policy'] == 'cribado-plateau-v1'


def test_default_declaration_keeps_legacy_shape():
    assert 'shortlist_policy' not in validate_declaration({'parameters': {}})


def test_single_point_falls_back():
    from backend_nautilus.campaign.plateau import select_plateau
    points = [{'point_id': 'p0000', 'offsets': []}]
    result = select_plateau(points, {'p0000': {'total_trades': 10, 'total_pnl_haircut': 5}}, 3, 10)
    assert result['shortlist'] == ['p0000']
    assert result['fallback'] == 'no_plateau'


def test_boundary_support_and_diversity():
    from backend_nautilus.campaign.plateau import select_plateau
    points = [{'point_id': f'p{i:04}', 'offsets': [i, 0]} for i in range(5)]
    metrics = {p['point_id']: {'total_trades': 10, 'total_pnl_haircut': v} for p, v in zip(points, [-1, 2, -1, 2, 2])}
    result = select_plateau(points, metrics, 3, 10)
    assert result['diagnostics']['p0003']['support'] == {'numerator': 2, 'denominator': 3}
    assert result['diagnostics']['p0004']['support'] == {'numerator': 2, 'denominator': 2}
    assert result['shortlist'][0] == 'p0000' and len(result['shortlist']) <= 3


@pytest.fixture
def complete_fake_coverage(monkeypatch):
    from datetime import date
    original = wrapper.execute
    def execute(args, runner=None):
        if runner is None:
            return original(args, runner)
        def covered(command):
            result = runner(command)
            if '--use-nautilus-cache' in command:
                path = Path(command[command.index('--output') + 1]) / 'metrics.json'
                data = json.loads(path.read_text())
                days = (date.fromisoformat(args.is_to) - date.fromisoformat(args.is_from)).days + 1
                data.update(days_requested=days, days_covered=days, days_missing=[])
                path.write_text(json.dumps(data))
            return result
        return original(args, covered)
    monkeypatch.setattr(wrapper, 'execute', execute)


def test_opt_in_artifact_is_rederived_and_tamper_refused(setup, complete_fake_coverage):
    args, declaration = setup
    declaration['shortlist_policy'] = 'cribado-plateau-v1'
    args.opt_json = json.dumps(declaration)
    assert wrapper.execute(args, Runner()) == 0
    path = Path(args.out_dir, 'optimization.json')
    artifact = json.loads(path.read_text())
    assert artifact['shortlist_policy'] == 'cribado-plateau-v1'
    assert artifact['selection_diagnostics']
    assert verify(args, declaration)[0] == Verdict.PASS
    artifact['selection_diagnostics']['fallback'] = 'tampered'
    path.write_text(json.dumps(artifact))
    assert verify(args, declaration)[0] == Verdict.INCONCLUSIVE


def test_normalized_diversity_includes_exact_quarter_and_refuses_less():
    from backend_nautilus.campaign.plateau import select_plateau

    def select(steps):
        offsets = [0] + list(range(-1, -steps - 1, -1)) + list(range(1, steps + 1))
        points = [{'point_id': f'p{i:04}', 'offsets': [offset]} for i, offset in enumerate(offsets)]
        metrics = {p['point_id']: {'total_trades': 10, 'total_pnl_haircut': 1} for p in points}
        return select_plateau(points, metrics, 2, 10)

    assert select(2)['decision_order'] == ['p0000', 'p0001']  # 1 / 4
    assert select(3)['decision_order'] == ['p0000', 'p0002']  # 1 / 6 rejected


def test_support_exactly_half_and_below_with_integer_and_constant_axes():
    from backend_nautilus.campaign.plateau import select_plateau
    points = [{'point_id': f'p{i:04}', 'offsets': list(c)} for i, c in enumerate([(0, 0), (-1, 0), (1, 0)])]
    values = [1, 1, -1]
    metrics = {p['point_id']: {'total_trades': 10, 'total_pnl_haircut': v} for p, v in zip(points, values)}
    result = select_plateau(points, metrics, 3, 10)
    assert result['diagnostics']['p0002']['support'] == {'numerator': 1, 'denominator': 2}
    assert result['diagnostics']['p0002']['plateau'] is False
    assert result['axes'][1]['n_steps'] == 0


def test_half_support_is_inclusive_and_less_is_excluded():
    from backend_nautilus.campaign.plateau import select_plateau
    coords = [(0, 0)] + [(x, y) for x in (-1, 0, 1) for y in (-1, 0, 1) if (x, y) != (0, 0)]
    points = [{'point_id': f'p{i:04}', 'offsets': list(c)} for i, c in enumerate(coords)]
    metrics = {p['point_id']: {'total_trades': 10, 'total_pnl_haircut': 1 if c in {(-1, -1), (-1, 0), (1, 1)} else -1} for p, c in zip(points, coords)}
    result = select_plateau(points, metrics, 3, 10)
    half = result['diagnostics'][points[coords.index((-1, -1))]['point_id']]
    below = result['diagnostics'][points[coords.index((1, 1))]['point_id']]
    assert half['support'] == {'numerator': 2, 'denominator': 4} and half['plateau']
    assert below['support'] == {'numerator': 1, 'denominator': 4} and not below['plateau']


def test_ties_use_own_pnl_then_grid_order():
    from backend_nautilus.campaign.plateau import select_plateau
    offsets = [0, 3, -3, -2, -1, 1, 2]
    points = [{'point_id': f'p{i:04}', 'offsets': [offset]} for i, offset in enumerate(offsets)]
    values = {0: 1, 3: 3, -3: 5, -2: 3, -1: 1, 1: 1, 2: 5}
    metrics = {p['point_id']: {'total_trades': 10, 'total_pnl_haircut': values[o]} for p, o in zip(points, offsets)}
    result = select_plateau(points, metrics, 3, 10)
    assert result['diagnostics']['p0001']['median'] == result['diagnostics']['p0002']['median'] == '4'
    assert result['decision_order'][:3] == ['p0000', 'p0002', 'p0001']
    metrics = {p['point_id']: {'total_trades': 10, 'total_pnl_haircut': 1} for p in points}
    assert select_plateau(points, metrics, 2, 10)['decision_order'] == ['p0000', 'p0001']


def test_fallback_is_rank_v2_with_base_and_k_limit():
    from backend_nautilus.campaign.plateau import select_plateau
    coords = [(0, 0)] + [(x, y) for x in (-1, 0, 1) for y in (-1, 0, 1) if (x, y) != (0, 0)]
    points = [{'point_id': f'p{i:04}', 'offsets': list(c)} for i, c in enumerate(coords)]
    values = {(-1, -1): 2, (1, 1): 8}
    metrics = {p['point_id']: {'total_trades': 10, 'total_pnl_haircut': values.get(c, -1)} for p, c in zip(points, coords)}
    result = select_plateau(points, metrics, 2, 10)
    assert result['fallback'] == 'no_plateau'
    assert result['decision_order'] == ['p0000', points[coords.index((1, 1))]['point_id']]
    assert result['shortlist'] == ['p0000', points[coords.index((1, 1))]['point_id']]


def test_legacy_v2_artifact_still_verifies_and_resumes(setup):
    args, declaration = setup
    runner = Runner()
    assert wrapper.execute(args, runner) == 0
    path = Path(args.out_dir, 'optimization.json')
    old = json.loads(path.read_text())
    assert old['shortlist_policy'] == 'cribado-rank-v2'
    assert verify(args, declaration)[0] == Verdict.PASS
    runner.calls.clear()
    assert wrapper.execute(args, runner) == 0
    assert not runner.calls
    assert json.loads(path.read_text()) == old


def test_report_refuses_tampered_plateau_diagnostics(opt_env, complete_fake_coverage):
    import hashlib
    from backend_nautilus.campaign import authoring
    from backend_nautilus.campaign.reporting import ReportIntegrityError, build_candidate_status_report
    db, store, config, _ = _opt_store(opt_env)
    params = json.loads(store.get_candidate_full('d')['params_json'])
    params['optimization']['shortlist_policy'] = 'cribado-plateau-v1'
    raw_params = json.dumps(params)
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, approved_params_sha256=? WHERE candidate_id=?', (raw_params, authoring.compute_params_sha256(raw_params), 'd'))
    store._conn.commit()
    outcome = _run(opt_env, store, config, _Child(lambda data: 10), [])
    assert outcome['status'] == 'OPTIMIZED'
    panel = next(s for s in build_candidate_status_report(store, campaign_id='c', candidate_id='d').stages if s.gate_id == 'optimization')
    assert panel.integrity_checked
    row = next(r for r in store.list_gate_results('d') if r['gate_id'] == 'optimization')
    path = Path(row['artifact_path'])
    artifact = json.loads(path.read_text())
    artifact['selection_diagnostics']['fallback'] = 'tampered'
    data = json.dumps(artifact).encode()
    path.write_bytes(data)
    store._conn.execute('UPDATE campaign_gate_results SET artifact_sha256=? WHERE id=?', (hashlib.sha256(data).hexdigest(), row['id']))
    store._conn.commit()
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='c', candidate_id='d')


def test_winner_uses_only_replay_ratio():
    points = [{'point_id': 'p0000'}, {'point_id': 'p0001'}]
    def replay(pnl):
        return {'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill', 'total_trades': 10, 'total_pnl_haircut': pnl, 'max_drawdown_abs': 2}
    assert select_winner(points, {'p0000': replay(10), 'p0001': replay(20)})['point_id'] == 'p0001'
