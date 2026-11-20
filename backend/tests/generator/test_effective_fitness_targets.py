import pytest

from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig


def test_effective_defaults_and_prompt():
    from backend.generator.fitness import effective_llm_fitness_targets
    targets = effective_llm_fitness_targets({})
    assert targets['min_win_rate'] == 40 and targets['max_stagnation'] == 30
    text = PromptBuilder(LLMRunConfig(run_id='test', catalog_snapshot={'allowed_catalog': {'general': []}}), DesignerConfig())._format_fitness_targets()
    assert 'Win Rate mínimo' in text and '≥ 40' in text
    assert 'Estancamiento' in text and '≤ 30' in text


def test_custom_targets_and_disabled_average():
    from backend.generator.fitness import effective_llm_fitness_targets
    targets = {'max_consec_loss': 7, 'min_avg_pnl_enabled': False, 'min_payout': 1.2}
    assert effective_llm_fitness_targets(targets)['max_consec_loss'] == 7
    text = PromptBuilder(LLMRunConfig(run_id='test', fitness_targets=targets, catalog_snapshot={'allowed_catalog': {'general': []}}), DesignerConfig())._format_fitness_targets()
    assert '≤ 7' in text and 'Pérdidas consecutivas' in text
    assert 'PnL promedio' not in text and '1.2' in text


@pytest.mark.parametrize('targets', [{}, {'min_win_rate': '0', 'min_avg_pnl_enabled': False},
    {'min_pf': '2', 'max_dd': '3', 'min_trades': '4', 'min_win_rate': '5', 'max_consec_loss': '6',
     'min_avg_pnl': '7', 'min_avg_pnl_enabled': True, 'max_stagnation': '8', 'min_payout': '9'}])
def test_filter_mapping_preserved(targets):
    from backend.generator.fitness import FitnessFilters
    from backend.generator.llm_designer.iterator import _make_fitness_filters
    expected = FitnessFilters(min_profit_factor=float(targets.get('min_pf', 1.0)), max_drawdown_pct=float(targets.get('max_dd', 15.0)),
        min_trades=int(targets.get('min_trades', 10)), min_win_rate=float(targets.get('min_win_rate', 40.0)),
        max_consecutive_losses=int(targets.get('max_consec_loss', 15)), min_avg_trade_pnl=float(targets.get('min_avg_pnl', 0.0)),
        min_avg_trade_pnl_enabled=targets.get('min_avg_pnl_enabled') is not False,
        max_stagnation_pct=float(targets.get('max_stagnation', 30.0)), min_payout_ratio=float(targets.get('min_payout', 0.0)))
    assert _make_fitness_filters(LLMRunConfig(run_id='test', fitness_targets=targets)) == expected


def test_preflight_reports_effective_targets(monkeypatch):
    from backend.api import generator_routes as routes
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **kw: None)
    monkeypatch.setattr(routes, '_preflight_launch_checks', lambda body: {'milestone_configured': True, 'engine_available': True, 'run_in_progress': None, 'config_errors': []})
    body = routes.LLMRunBody(strategy_brief='x', run_config={'date_from': '2026-03-01', 'date_to': '2026-03-02', 'fitness_targets': {'min_win_rate': 0}})
    effective = routes.llm_launch_preflight(body)['effective_fitness_targets']
    assert effective['min_win_rate'] == 0 and effective['max_stagnation'] == 30


def test_classic_run_persists_effective_targets(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api import generator_routes as routes
    storage = MagicMock()
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    storage.get_running_batch_run = AsyncMock(return_value=None)
    storage.save_llm_run = AsyncMock()
    storage.merge_run_config_json = AsyncMock()
    storage.record_worker_launch = AsyncMock(side_effect=ValueError('stop before spawn'))
    engine = MagicMock()
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', engine)
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_current_task', None)
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **kw: None)
    monkeypatch.setattr(routes, 'build_allowed_catalog_from_registry', lambda **kw: {'general': []})
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.post('/api/generator/llm/runs', json={'strategy_brief': 'x', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-02', 'fitness_targets': {'min_win_rate': 0}, 'indicator_filters': {'modules': ['general']}}})
    assert response.status_code == 409, response.text
    patch = storage.merge_run_config_json.await_args.args[1]
    assert patch['effective_fitness_targets']['min_win_rate'] == 0
    assert patch['effective_fitness_targets']['max_stagnation'] == 30


def test_staged_run_persists_effective_targets(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api import generator_routes as routes
    from backend.tests.generator.strategy_intent_test_helpers import request_payload
    storage = MagicMock()
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    storage.get_running_batch_run = AsyncMock(return_value=None)
    storage.find_idempotent_request = AsyncMock(return_value=None)
    storage.admit_request_aware_llm_run = AsyncMock(side_effect=lambda run, intent, runtime: (run.run_id, intent.request_id, True))
    storage.merge_run_config_json = AsyncMock()
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', MagicMock())
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_current_task', None)
    monkeypatch.setattr(routes, 'build_allowed_catalog_from_registry', lambda **kw: {'general': []})
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.post('/api/generator/llm/runs', json={'strategy_request': request_payload(mode='staged', ambiguities=['uncertain'])})
    assert response.status_code == 200, response.text
    runtime = storage.admit_request_aware_llm_run.await_args.args[2]
    assert 'effective_fitness_targets' not in runtime  # admission hash unchanged
    patch = storage.merge_run_config_json.await_args.args[1]
    assert patch['effective_fitness_targets']['min_win_rate'] == 40
    assert patch['effective_fitness_targets']['max_stagnation'] == 30
