"""Pure true-WFO policy and declaration contracts."""
import hashlib
import json
import pytest
from backend_nautilus.campaign.authoring import compute_params_sha256
from backend_nautilus.campaign.errors import InvalidApprovedParametersError
from backend_nautilus.campaign.contracts import Verdict


def test_true_wfo_requires_explicit_safety_inputs():
    with pytest.raises(InvalidApprovedParametersError):
        compute_params_sha256(json.dumps({"true_wfo": {}}))


def test_declaration_limits_and_strategy_hold():
    from backend_nautilus.campaign.optimization_policy import validate_true_wfo
    declaration = {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}
    optimization = {'parameters': {'required_conditions.0.value': {'step': 1, 'n_steps': 1}}, 'max_points': 50}
    assert validate_true_wfo(declaration, optimization, {'exit_config': {'max_hold_seconds': 86400}}) == declaration
    for bad in (dict(declaration, embargo_days=0), dict(declaration, budget_margin=-1), dict(declaration, purge_days=True)):
        with pytest.raises(ValueError):
            validate_true_wfo(bad, optimization)
    for bad in (dict(optimization, max_points=51), dict(optimization, shortlist_k=3)):
        with pytest.raises(ValueError):
            validate_true_wfo(declaration, bad)
    with pytest.raises(ValueError):
        validate_true_wfo(declaration, optimization, {'exit_config': {'max_hold_seconds': 86401}})


def test_cribado_order_and_stability():
    from backend_nautilus.campaign.true_wfo import order_train, stability
    points = [{'point_id': 'p0000'}, {'point_id': 'p0001'}, {'point_id': 'p0002'}]
    metrics = {p['point_id']: {'total_trades': 10, 'total_pnl': n} for p, n in zip(points, (1, 2, 3))}
    assert order_train(points, metrics) == ['p0000', 'p0002']
    assert stability([{'x': 0}, {'x': 5}, {'x': 10}], {'x': (0, 10)}) == {'maximum': 0.5, 'median': 0.5}


def test_budget_admission_boundary():
    from backend_nautilus.campaign.true_wfo import budget_admitted
    assert budget_admitted(50, 0.1, 34452)
    assert not budget_admitted(50, 0.1, 34451)
    with pytest.raises(ValueError):
        budget_admitted(51, 0.1, 16500)


def test_select_requires_all_hash_verified_replays():
    from backend_nautilus.campaign.true_wfo import select_train
    points = [{'point_id': 'p0000'}, {'point_id': 'p0001'}]
    result = select_train(points, {})
    assert result['verdict'] == 'INCONCLUSIVE'
    assert result['winner'] is None
    assert result['reason']


def test_stage_dsr_uses_haircut_adjusted_ordered_returns():
    from backend_nautilus.campaign.true_wfo import forward_returns, stage_dsr
    raw = json.dumps([{'exit_time': 2, 'pnl_net': -1},
                      {'exit_time': 1, 'pnl_net': 2, 'haircut_cost_usdt': 0.5}]).encode()
    returns = forward_returns([raw], 100)
    assert returns == [0.015, -0.01]
    dsr, incomplete, inputs = stage_dsr(returns, 1)
    assert dsr is None and incomplete and inputs == {'n_trials': 1, 'n_returns': 2, 'dsr': None}
    with pytest.raises(ValueError):
        forward_returns([json.dumps([{'exit_time': 1, 'pnl_net': float('nan')}]).encode()], 100)


def test_forward_warning_not_accepted():
    from backend_nautilus.campaign.true_wfo import forward_verdict
    samples = [{'train_pct': 10, 'forward_pct': 5, 'trades': 10, 'open_beyond_bound': False}] * 3
    assert forward_verdict(samples) == 'INCONCLUSIVE'


def test_library_approval_rejects_missing_bound_yaml():
    from backend_nautilus.campaign.authoring import approve_parameters
    class Store:
        def get_campaign(self, campaign_id): return {'campaign_id': campaign_id}
        def get_candidate(self, candidate_id): return {'campaign_id': 'c', 'state': 'IDEA'}
        def get_candidate_full(self, candidate_id): return {'params_json': None}
        def approve_parameters(self, **kwargs): pytest.fail('must not persist')
    params = {'true_wfo': {'holding_bound_days': 1, 'purge_days': 0, 'embargo_days': 1, 'budget_margin': 0},
              'optimization': {'parameters': {'required_conditions.0.value': {'step': 1, 'n_steps': 1}}, 'max_points': 50}}
    with pytest.raises(InvalidApprovedParametersError):
        approve_parameters(Store(), campaign_id='c', candidate_id='d', params_json=json.dumps(params), ts_ms=1)


def test_library_approval_checks_verified_yaml(monkeypatch):
    from backend_nautilus.campaign import library
    from backend_nautilus.campaign.authoring import approve_parameters
    class Store:
        raw = b'exit_config: {max_hold_seconds: 86401}'
        saved = False
        def get_campaign(self, campaign_id): return {'campaign_id': campaign_id}
        def get_candidate(self, candidate_id): return {'campaign_id': 'c', 'state': 'IDEA'}
        def get_candidate_full(self, candidate_id): return {'params_json': None}
        def get_strategy_version(self, version_id): return {'yaml_bytes': self.raw}
        def approve_parameters(self, **kwargs): self.saved = True
    monkeypatch.setattr(library, 'list_strategy_links', lambda store: [{'campaign_id': 'c', 'candidate_id': 'd', 'config_id': 'cfg'}])
    monkeypatch.setattr(library, 'get_strategy_config', lambda store, config_id: {'version_id': 'v'})
    params = {'true_wfo': {'holding_bound_days': 1, 'purge_days': 0, 'embargo_days': 1, 'budget_margin': 0},
              'optimization': {'parameters': {'required_conditions.0.value': {'step': 1, 'n_steps': 1}}, 'max_points': 50}}
    from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
    params['campaign_oos_policy'] = DEFAULT_OOS_POLICY
    store = Store()
    with pytest.raises(InvalidApprovedParametersError):
        approve_parameters(store, campaign_id='c', candidate_id='d', params_json=json.dumps(params), ts_ms=1)
    assert not store.saved
    store.raw = b'exit_config: {max_hold_seconds: 86400}'
    approve_parameters(store, campaign_id='c', candidate_id='d', params_json=json.dumps(params), ts_ms=1)
    assert store.saved


def test_forward_dsr_flow_thresholds():
    from backend_nautilus.campaign.true_wfo import forward_verdict
    samples = [{'train_pct': 10, 'forward_pct': 8, 'trades': 10, 'open_beyond_bound': False}] * 3
    assert forward_verdict(samples, dsr=0.61) == 'PASS'
    assert forward_verdict(samples, dsr=0.6) == 'INCONCLUSIVE'
    assert forward_verdict(samples, dsr=0.2) == 'FAIL'
    assert forward_verdict(samples, dsr_incomplete=True) == 'INCONCLUSIVE'


def test_fold_geometry_and_budget():
    from backend_nautilus.campaign.true_wfo import folds, estimate_budget
    result = folds('2026-01-01', '2026-02-28', purge_days=1, embargo_days=1)
    assert [(f.is_from, f.is_to, f.oos_from, f.oos_to) for f in result] == [
        ('2026-01-01', '2026-01-10', '2026-01-13', '2026-01-17'),
        ('2026-01-06', '2026-01-15', '2026-01-18', '2026-01-22'),
        ('2026-01-11', '2026-01-20', '2026-01-23', '2026-01-27')]
    assert estimate_budget(50, 0.1) == pytest.approx(34452)


def test_train_selection_cannot_consume_forward_or_cribado():
    from backend_nautilus.campaign.true_wfo import select_train
    points = [{'point_id': 'p0000'}, {'point_id': 'p0001'}]
    metrics = lambda pnl: {'total_trades': 10, 'total_pnl_haircut': pnl, 'max_drawdown_abs': 1, 'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill'}
    def evidence(pnl):
        raw = json.dumps(metrics(pnl)).encode()
        return {'metrics_bytes': raw, 'metrics_sha256': hashlib.sha256(raw).hexdigest()}
    first, second = evidence(3), evidence(2)
    assert select_train(points, {'p0000': first, 'p0001': second})['winner']['point_id'] == 'p0000'
    assert select_train(points, {'p0000': first, 'p0001': evidence(3)})['winner']['point_id'] == 'p0000'
    assert select_train(points, {'p0000': first})['verdict'] == 'INCONCLUSIVE'
    assert select_train(points, {'p0000': first, 'p0001': dict(second, metrics_sha256='0' * 64)})['verdict'] == 'INCONCLUSIVE'
    with pytest.raises(TypeError):
        select_train(points, {'p0000': first}, forward={'p0000': 100}, cribado={})


def test_selection_complete_financial_failure_and_mixed_evidence():
    from backend_nautilus.campaign.true_wfo import select_train
    points = [{'point_id': 'p0000'}, {'point_id': 'p0001'}]
    def evidence(pnl, trades):
        raw = json.dumps({'total_trades': trades, 'total_pnl_haircut': pnl,
                          'max_drawdown_abs': 1, 'result_class': 'VALIDATED',
                          'execution_mode': 'nautilus_trade_fill'}).encode()
        return {'metrics_bytes': raw, 'metrics_sha256': hashlib.sha256(raw).hexdigest()}
    losing, inactive, winning = evidence(-1, 10), evidence(5, 9), evidence(2, 10)
    failure = select_train(points, {'p0000': losing, 'p0001': inactive})
    assert failure['verdict'] == 'FAIL' and failure['winner'] is None and failure['reason']
    missing = select_train(points, {'p0000': losing})
    assert missing['verdict'] == 'INCONCLUSIVE' and missing['winner'] is None and missing['reason']
    mixed = select_train(points, {'p0000': losing, 'p0001': winning})
    assert mixed['verdict'] == 'PASS' and mixed['winner']['point_id'] == 'p0001'


def test_forward_and_integrity_first():
    from backend_nautilus.campaign.true_wfo import forward_verdict, combine_verdicts
    samples = [{'train_pct': 10, 'forward_pct': 8, 'trades': 10, 'open_beyond_bound': False}] * 3
    assert forward_verdict(samples) == 'PASS'
    assert forward_verdict([dict(samples[0], trades=9), *samples[1:]]) == 'INCONCLUSIVE'
    assert forward_verdict([dict(samples[0], open_beyond_bound=True), *samples[1:]]) == 'INCONCLUSIVE'
    assert combine_verdicts(Verdict.FAIL, Verdict.PASS, integrity_ok=False) == Verdict.ENGINE_ERROR
    assert combine_verdicts(Verdict.FAIL, Verdict.PASS, integrity_ok=True) == Verdict.FAIL
