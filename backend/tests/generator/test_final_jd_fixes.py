import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.generator.llm_designer.hypothesis_planner import HypothesisPlanner, PlannerResult
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import IterationOutcome, IterationResult
from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator
from backend.tests.generator.test_structured_iterator import _valid_draft_json


@pytest.mark.asyncio
async def test_planner_requests_text():
    from backend.llm.base import ResponseFormat
    provider = SimpleNamespace(generate=AsyncMock(side_effect=RuntimeError('offline')))
    await HypothesisPlanner(provider).plan_brief({'direction': 'BOTH', 'archetypes': []}, None, {}, [])
    assert provider.generate.await_args.args[0].response_format == ResponseFormat.TEXT


def test_composed_audit_redacts_nested_card_and_critic():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
    result._hypothesis_card = {'card': {'mechanism': 'api_key=SYNTHETIC_CREDENTIAL'}}
    result._critic_issues = [{'evidence': 'Bearer syntheticcredential'}]
    result._structured_draft_audit = {'raw_response': '[redacted]'}
    blob = StrategyIterator._iteration_audit_blob(result)
    assert 'SYNTHETIC_CREDENTIAL' not in blob and 'syntheticcredential' not in blob
    parsed = json.loads(blob)
    assert isinstance(parsed['hypothesis_card']['card'], dict)
    assert isinstance(parsed['critic_issues'], list)


@pytest.mark.asyncio
async def test_semantic_repair_respects_combined_spend(tmp_path, monkeypatch):
    from backend.generator.features import GeneratorFeatures
    import backend.generator.llm_designer.iterator as module
    iterator, provider, _, _ = setup_iterator(False, 'off', PlannerResult())
    iterator._cfg.features = GeneratorFeatures(structured_strategy_draft_v1=True)
    iterator._cfg.max_budget_usd = .30
    iterator._total_cost = .20
    provider.generate.return_value.usage.estimated_cost_usd = .15
    draft, _ = _valid_draft_json()
    names = [c['indicator'] for group in ('required_conditions', 'optional_conditions') for c in json.loads(draft)[group]]
    iterator._structured_adapter().allowed_catalog = {'general': names}
    provider.generate.return_value.content = draft
    issue = SimpleNamespace(rule_id='R02', message='bad', offending_indicators=[], details={})
    monkeypatch.setattr(module, 'validate_strategy_for_archetype', lambda **kwargs: SimpleNamespace(is_valid=False, errors=[issue]))
    await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert provider.generate.await_count == 1


@pytest.mark.asyncio
async def test_iterations_hide_feature_fields_for_historical_runs(monkeypatch):
    from backend.api import generator_routes as routes
    audit = json.dumps({'hypothesis_card': {'card': {'mechanism': 'x'}}, 'critic_issues': [{'code': 'x'}]})
    storage = SimpleNamespace(get_run_detail=AsyncMock(return_value={}), get_run_config_dict=AsyncMock(return_value={}), get_run_iterations=AsyncMock(return_value=[{'llm_audit_json': audit}]))
    monkeypatch.setattr(routes, '_get_storage', lambda: storage)
    rows = await routes.llm_run_iterations('historical', only_passed=False)
    assert 'hypothesis_card' not in rows[0] and 'critic_issues' not in rows[0]
