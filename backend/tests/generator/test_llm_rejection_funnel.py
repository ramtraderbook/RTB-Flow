"""Rejection evidence and the per-stage funnel of LLM runs (S11)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import generator_routes as routes
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import IterationOutcome, IterationResult
from backend.generator.models import LLMRunConfig
from backend.generator.rejection_funnel import build_rejection_funnel
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database

EVIDENCE = {'activity_gate': {'verdict': 'rejected', 'failed_tier': 'activity', 'rule': 'min_trades',
                              'observed': 3, 'required': 5, 'window_days': 10}}


@pytest.mark.asyncio
async def test_iterations_keep_screening_evidence_and_expose_rejection_reasons(tmp_path):
    db = Database(str(tmp_path / 'isolated.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(run_id='run_1', strategy_brief='Order flow scalping',
                                                date_from='2026-03-01', date_to='2026-03-10',
                                                indicator_filters={'modules': ['general', 'orderflow']}))
        iterator = object.__new__(StrategyIterator)
        iterator._run = SimpleNamespace(run_id='run_1')
        iterator._storage = storage
        iterator._cfg = SimpleNamespace(provider='opencode_zen', model='gpt-6.1-sol')
        failures = ['screening_activity(min_trades)']
        result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS, yaml_content='name: a',
                                 strategy_name='a', filter_failures=failures)
        await iterator._persist_iteration(
            result, 1, metrics={'total_trades': 3, 'screening_evidence': EVIDENCE},
            fitness_result=SimpleNamespace(fitness_score=0.0, passes_filters=False,
                                           filter_failures=failures, direction='LONG'))
        await storage.save_rejected_strategy('run_1', 2, 'b', 'bad: [', 'parse', 'YAML inválido', 'fail_parse')
        rows = {row['iteration']: row for row in await storage.get_run_iterations('run_1')}
    finally:
        await db.close()
    assert rows[1]['fitness_json']['screening_evidence'] == EVIDENCE
    assert rows[1]['rejection_layer'] is None
    assert rows[2]['rejection_layer'] == 'parse'
    assert rows[2]['rejection_details'] == {'layer': 'parse', 'summary': 'YAML inválido', 'payload': None}


def test_funnel_counts_each_stage_and_screening_rule():
    rejected_prefilter = {'financial_prefilter': {'verdict': 'rejected', 'approximate': True, 'failures': ['PF']}}
    rows = [{'outcome': o} for o in (
        'fail_provider', 'fail_parse', 'fail_validate', 'fail_validate', 'fail_backtest', 'pass', 'skipped',
        'backtesting')]
    rows += [{'outcome': 'fail_validate', 'rejection_layer': 'cribado_gate'},
             {'outcome': 'fail_fitness', 'fitness_json': {'screening_evidence': EVIDENCE}},
             {'outcome': 'fail_fitness', 'fitness_json': {'screening_evidence': rejected_prefilter}},
             {'outcome': None}]
    assert build_rejection_funnel(rows) == {
        'attempts': 9, 'in_progress': 1, 'skipped': 1, 'unclassified': 1, 'candidates': 1,
        'stages': [
            {'stage': 'llm_response', 'entered': 9, 'rejected': 1},
            {'stage': 'parse', 'entered': 8, 'rejected': 1},
            {'stage': 'validation', 'entered': 7, 'rejected': 3},
            {'stage': 'backtest', 'entered': 4, 'rejected': 1},
            {'stage': 'screening', 'entered': 3, 'rejected': 2},
        ],
        'by_rejection_layer': {'cribado_gate': 1},
        'by_screening_rule': {'min_trades': 1, 'financial_prefilter': 1},
    }


def test_funnel_endpoint_is_read_only_and_unknown_run_is_404():
    storage = MagicMock()
    storage.get_run_detail = AsyncMock(return_value={'run_id': 'run_1'})
    storage.get_run_iterations = AsyncMock(return_value=[
        {'outcome': 'pass'}, {'outcome': 'fail_parse', 'rejection_layer': 'parse'}])
    routes.set_generator_components(MagicMock(), storage, ws_manager=None)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.get('/api/generator/llm/runs/run_1/funnel')
        assert response.status_code == 200
        assert response.json()['candidates'] == 1
        assert response.json()['by_rejection_layer'] == {'parse': 1}
        assert [call[0] for call in storage.method_calls] == ['get_run_detail', 'get_run_iterations']
        storage.get_run_detail = AsyncMock(return_value=None)
        assert client.get('/api/generator/llm/runs/missing/funnel').status_code == 404
