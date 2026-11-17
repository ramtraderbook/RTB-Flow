"""Critic evidence is bound to exactly the inspected persisted YAML."""
import hashlib
import json

import pytest
import yaml

from backend.generator.llm_designer.models import IterationOutcome, IterationResult
from backend.generator.llm_designer.hypothesis_planner import PlannerResult
from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator


@pytest.mark.asyncio
async def test_critic_binding_changes_to_mismatch_on_byte_mutation():
    iterator, _, _, _ = setup_iterator(False, 'off', PlannerResult())
    data = {'name': 'test', 'direction': 'LONG', 'required_conditions': []}
    text = yaml.safe_dump(data)
    result = IterationResult(iteration=1, outcome=IterationOutcome.PASS, yaml_content=text)
    await iterator._apply_hypothesis_critic(result, data, 1)
    audit = json.loads(iterator._iteration_audit_blob(result))
    assert audit['critic_yaml_binding']['inspected_sha256'] == hashlib.sha256(text.encode()).hexdigest()
    assert audit['critic_yaml_binding']['status'] == 'verified'
    result.yaml_content += '\n'
    audit = json.loads(iterator._iteration_audit_blob(result))
    assert audit['critic_yaml_binding']['status'] == 'mismatch'
    assert 'critic_issues' in audit


def test_off_audit_is_unchanged():
    from backend.generator.llm_designer.iterator import StrategyIterator
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE, audit_blob='{ "x": 1 }')
    assert StrategyIterator._iteration_audit_blob(result) == '{ "x": 1 }'


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected", [False, True])
async def test_binding_matches_actual_database_bytes(tmp_path, rejected):
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database
    db = Database(str(tmp_path / "binding.db"))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator, _, _, _ = setup_iterator(False, "off", PlannerResult())
        iterator._storage = storage
        await storage.save_llm_run(iterator._run)
        data = {"name": "test", "direction": "LONG", "required_conditions": []}
        text = yaml.safe_dump(data)
        result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE, yaml_content=text, yaml_raw="raw response bytes")
        await iterator._apply_hypothesis_critic(result, data, 1)
        await iterator._persist_iteration(result, 1)
        if rejected:
            await iterator._persist_rejected(result, 1, "critic", "blocked")
        row = (await storage.get_run_iterations(iterator._run.run_id))[0]
        binding = json.loads(row["llm_audit_json"])["critic_yaml_binding"]
        actual = hashlib.sha256(row["yaml_content"].encode()).hexdigest()
        assert binding["persisted_sha256"] == actual
        assert binding["status"] == ("mismatch" if rejected else "verified")
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('critic_on', [True, False])
async def test_iterations_api_exposes_binding_only_when_critic_flag_persisted(tmp_path, monkeypatch, critic_on):
    from unittest.mock import AsyncMock

    import httpx
    from fastapi import FastAPI

    from backend.api import generator_routes as routes
    from backend.generator.models import LLMRunConfig
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database

    db = Database(str(tmp_path / 'binding.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(run_id='run', strategy_brief='b', date_from='2026-01-01',
                                                date_to='2026-01-02', indicator_filters={'modules': ['general']}))
        binding = {'schema_version': 1, 'inspected_sha256': 'a', 'persisted_sha256': 'b', 'status': 'mismatch'}
        audit = json.dumps({'critic_issues': [], 'critic_yaml_binding': binding})
        await storage.save_rejected_strategy('run', 1, 's1', 'raw', 'critic', 'x', 'fail_validate', audit_blob=audit)
        await storage.save_rejected_strategy('run', 2, 's2', 'raw', 'parse', 'x', 'fail_parse', audit_blob='{"critic_yaml_binding": 7}')
        for number, status in ((3, []), (4, {})):
            await storage.save_rejected_strategy('run', number, f's{number}', 'raw', 'parse', 'x', 'fail_parse',
                                                 audit_blob=json.dumps({'critic_yaml_binding': {'status': status}}))
        monkeypatch.setattr(storage, 'get_run_config_dict', AsyncMock(return_value={
            'designer': {'features': {'hypothesis_critic_v1': critic_on}}}))
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI()
        app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            rows = (await client.get('/api/generator/llm/runs/run/iterations')).json()
        if critic_on:
            assert rows[0]['critic_yaml_binding'] == binding
            # Malformed values (including unhashable statuses) are unknown, not shown, and never 500.
            assert [('critic_yaml_binding' in row) for row in rows] == [True, False, False, False]
        else:
            assert all('critic_yaml_binding' not in row for row in rows)
    finally:
        await db.close()
