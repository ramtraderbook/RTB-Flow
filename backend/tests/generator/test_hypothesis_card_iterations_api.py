import json

import httpx
import pytest
from fastapi import FastAPI

from backend.api import generator_routes as routes
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest.mark.asyncio
async def test_iteration_card_response_is_additive_read_only_and_handles_old_rows(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'generator.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(run_id='run', strategy_brief='scalp', date_from='2026-01-01', date_to='2026-01-02', indicator_filters={'modules': ['general']}))
        card = {'schema_version': 1, 'card': {'title': '<b>test</b>'}, 'card_sha256': 'hash', 'fingerprint': 'fp'}
        critic = [{'code': 'lookahead_wording', 'severity': 'warning', 'evidence': 'e', 'suggestion': 's'}]
        for iteration, audit in [(1, json.dumps({'hypothesis_card': card, 'existing': 'audit'})), (2, ''), (3, 'not json'),
                                 (4, json.dumps({'critic_issues': critic}))]:
            await storage.save_rejected_strategy('run', iteration, f's{iteration}', 'bad yaml', 'parse', 'bad', 'fail_parse', audit_blob=audit)
        before = db._conn.total_changes
        from unittest.mock import AsyncMock
        monkeypatch.setattr(storage, 'get_run_config_dict', AsyncMock(return_value={
            'designer': {'features': {'hypothesis_planner_v1': True, 'hypothesis_critic_v1': True}}
        }))
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI()
        app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/api/generator/llm/runs/run/iterations')
            assert response.status_code == 200
            rows = response.json()
            assert [row['iteration'] for row in rows] == [1, 2, 3, 4]
            assert [row['hypothesis_card'] for row in rows] == [card, None, None, None]
            # critic_issues es aditivo: solo aparece en filas donde el crítico corrió.
            assert [('critic_issues' in row) for row in rows] == [False, False, False, True]
            assert rows[3]['critic_issues'] == critic
            assert all('llm_audit_json' not in row for row in rows)
            assert rows[0]['rejection_layer'] == 'parse'
            assert rows[0]['rejection_details']['summary'] == 'bad'
            assert (await client.get('/api/generator/llm/runs/run/iterations?only_passed=true')).json() == []
            assert (await client.get('/api/generator/llm/runs/missing/iterations')).status_code == 404
        assert db._conn.total_changes == before
    finally:
        await db.close()
