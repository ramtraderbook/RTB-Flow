"""Opt-in PF floor applies only to the approximate financial prefilter."""

import importlib
import json
import sys
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.api import generator_routes as routes

from backend.api.generator_routes import LLMRunBody, RunBody, ScreeningGatesBody, _build_llm_run_config
from backend.generator.replay_approval import operator_filters_from_run_config, replay_approval


@pytest.fixture
def worker():
    # Keep imports inside each test and restore the caller's module state.
    existing = {name: module for name, module in sys.modules.items()
                if name == 'backend_nautilus' or name.startswith('backend_nautilus.')}
    try:
        yield importlib.import_module('backend_nautilus.generator.nautilus_batch_worker')
    finally:
        for name in list(sys.modules):
            if (name == 'backend_nautilus' or name.startswith('backend_nautilus.')) and name not in existing:
                sys.modules.pop(name, None)
        sys.modules.update(existing)


def test_api_floor_validation_and_unchanged_default_serialization():
    assert ScreeningGatesBody().model_dump(exclude_unset=True, exclude_none=True) == {}
    assert ScreeningGatesBody(prefilter_min_pf=None).model_dump(exclude_unset=True, exclude_none=True) == {}
    assert RunBody(screening_gates={"prefilter_min_pf": 0.85}).screening_gates.prefilter_min_pf == 0.85
    assert ScreeningGatesBody(prefilter_min_pf=1).prefilter_min_pf == 1
    without = LLMRunBody(strategy_brief='test', run_config={'screening_gates': {'min_trades_floor': 5}})
    null = LLMRunBody(strategy_brief='test', run_config={'screening_gates': {'min_trades_floor': 5, 'prefilter_min_pf': None}})
    expected = {'min_trades_floor': 5}
    assert _build_llm_run_config(without, 'fixed').to_db_dict()['screening_gates'] == expected
    assert _build_llm_run_config(null, 'fixed').to_db_dict()['screening_gates'] == expected
    for value in (0, -0.1, 1.01, float('nan'), float('inf')):
        with pytest.raises(ValidationError, match='prefilter_min_pf'):
            ScreeningGatesBody(prefilter_min_pf=value)


@pytest.mark.parametrize('floor', ['absent', None, 0.85])
def test_model_dumps_preserve_existing_gate_shape(floor):
    gates = {'min_trades_floor': 2, 'min_trades_per_day': 0.4,
             'max_trades_per_day': 8, 'min_active_bucket_pct': 0.6}
    requested = dict(gates)
    if floor != 'absent':
        requested['prefilter_min_pf'] = floor
    expected = dict(gates)
    if floor == 0.85:
        expected['prefilter_min_pf'] = floor
    auto = RunBody(screening_gates=requested)
    llm = LLMRunBody(strategy_brief='test', run_config={'screening_gates': requested})
    assert auto.screening_gates.model_dump() == expected
    assert llm.run_config.screening_gates.model_dump() == expected
    assert auto.model_dump()['screening_gates'] == expected
    assert llm.model_dump()['run_config']['screening_gates'] == expected
    assert auto.screening_gates.model_dump(mode='json') == expected
    assert json.loads(llm.model_dump_json())['run_config']['screening_gates'] == expected
    assert auto.screening_gates.model_dump(include={'min_trades_floor'}) == {'min_trades_floor': 2}
    assert 'prefilter_min_pf' not in auto.screening_gates.model_dump(exclude={'prefilter_min_pf'})


@pytest.mark.parametrize(('pf', 'failures', 'expected'), [
    (0.90, ['PF 0.90 < 1.0'], 'candidate'),
    (0.80, ['PF 0.80 < 1.0'], 'rejected'),
    (0.90, ['PF 0.90 < 1.0', 'DD -30.0% > -15.0%'], 'rejected'),
    (0.90, ['PF 0.90 < 1.0', 'PF data unavailable'], 'rejected'),
])
def test_prefilter_floor_only_changes_pf(worker, pf, failures, expected):
    config = {'screening_gates': {'enabled': True, 'financial_prefilter': True, 'prefilter_min_pf': 0.85}}
    result = SimpleNamespace(profit_factor=pf, passes_filters=False, filter_failures=failures)
    verdict = worker._build_financial_prefilter(config, result)
    assert verdict['verdict'] == expected
    for failure in failures[1:]:
        assert failure in verdict['failures']
    if pf < 0.85:
        assert verdict['failures'] == ['PF 0.80 < 0.85']


def test_prefilter_without_floor_preserves_previous_verdict(worker):
    result = SimpleNamespace(profit_factor=0.9, passes_filters=False, filter_failures=['PF 0.90 < 1.0'])
    config = {'screening_gates': {'enabled': True, 'financial_prefilter': True}}
    assert worker._build_financial_prefilter(config, result) == {
        'verdict': 'rejected', 'approximate': True, 'failures': ['PF 0.90 < 1.0']}


@pytest.mark.parametrize(('floor', 'expected'), [(None, None), (0.85, 0.85)])
def test_preflight_returns_request_snapshot_for_experimental_floor(monkeypatch, floor, expected):
    import backend.llm.catalog as catalog
    import backend.llm.factory as factory

    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, '_preflight_cost_bound', lambda *args: {})
    monkeypatch.setattr(routes, '_preflight_launch_checks', lambda body: {
        'milestone_configured': True, 'engine_available': True, 'run_in_progress': None, 'config_errors': []})
    monkeypatch.setattr(routes, '_engine', None)
    monkeypatch.setattr(catalog, 'load_catalog', lambda: {})
    monkeypatch.setattr(factory, 'list_available_providers', lambda: [])
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'scalping', 'designer': {'provider': 'openai', 'model': 'test'},
            'run_config': {'fitness_targets': {'min_pf': 1.0}, 'screening_gates': {}}}
    if floor is not None:
        body['run_config']['screening_gates']['prefilter_min_pf'] = floor
    with TestClient(app) as client:
        response = client.post('/api/generator/llm/preflight', json=body)
    assert response.status_code == 200
    result = response.json()
    assert result['effective_fitness_targets']['min_pf'] == 1.0
    assert result.get('prefilter_min_pf') == expected
    if floor is None:
        assert 'prefilter_min_pf' not in result


def test_replay_approval_uses_original_pf_target():
    filters = operator_filters_from_run_config({'fitness_targets': {'min_pf': 1.0}, 'screening_gates': {'prefilter_min_pf': 0.85}})
    metrics = {'total_trades': 20, 'profit_factor': 0.9, 'max_drawdown_pct': -1, 'win_rate': 50,
               'max_consecutive_losses': 1, 'avg_trade': 1}
    def judge(pf):
        return replay_approval({**metrics, 'profit_factor': pf}, [{'equity': 100}, {'equity': 101}], [],
                               filters, '2026-01-01', '2026-01-10', 'fresh')
    assert judge(0.9)['verdict'] == 'REJECTED'
    assert judge(1.0)['verdict'] == 'APPROVED'
