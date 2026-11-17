import hashlib
import json
import sys

import httpx
import pytest
from fastapi import FastAPI

import backend.api.generator_routes as routes
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


def test_projection_evidence_and_hashes():
    from backend.generator.research_record import build_candidate_research_record
    row = {'id': 1, 'run_id': 'r', 'iteration_number': 1, 'yaml_content': 'name: x\r\n', 'result_class': 'SCREENING', 'fitness_json': json.dumps({'screening_evidence': {'eligible': True}})}
    record = build_candidate_research_record(row, {}, {}, {})
    assert record['screening'] == {'result_class': 'SCREENING', 'eligibility': 'candidate'}
    assert record['fresh_replay']['approval'] == 'MISSING'
    assert record['yaml']['raw_sha256'] == hashlib.sha256(b'name: x\r\n').hexdigest()
    assert record['research'] == {'archetype': 'UNKNOWN', 'thesis_fingerprint': 'UNKNOWN', 'prompt_version': 'UNKNOWN'}
    lf = build_candidate_research_record({**row, 'yaml_content': 'name: x\n'}, {}, {}, {})
    assert record['yaml']['raw_sha256'] != lf['yaml']['raw_sha256']
    assert record['yaml']['canonical_sha256'] == lf['yaml']['canonical_sha256']
    assert build_candidate_research_record({}, {}, {}, {})['screening']['eligibility'] == 'unknown'
    for verdict in ('APPROVED', 'REJECTED'):
        facts = {'result_class': 'VALIDATED', 'approval': verdict}
        assert build_candidate_research_record(row, {}, {}, facts)['fresh_replay']['approval'] == verdict
    mismatch = build_candidate_research_record(row, {}, {}, {'result_class': 'VALIDATED', 'approval': 'APPROVED', 'raw_yaml_sha256': 'incorrect'})
    assert mismatch['fresh_replay']['hash_mismatch'] is True
    assert mismatch['fresh_replay']['approval'] == 'MISSING'


@pytest.mark.asyncio
async def test_endpoint_flag_and_read_only(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'records.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        conn = db._conn
        for run, enabled in [('on', True), ('off', False)]:
            config = {'designer': {'features': {'research_record_v1': enabled}}}
            await conn.execute("INSERT INTO generator_runs (run_id,status,mode,config_json,created_at) VALUES (?,'completed','llm',?,'now')", (run, json.dumps(config)))
            await conn.execute("INSERT INTO generator_strategies (run_id,strategy_name,direction,yaml_content,passes_filters,fitness_json,created_at) VALUES (?,'s','LONG','name: s',1,'{}','now')", (run,))
        await conn.commit()
        before = conn.total_changes
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI(); app.include_router(routes.router)
        baseline = FastAPI()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client, httpx.AsyncClient(transport=httpx.ASGITransport(app=baseline), base_url='http://test') as old:
            path = '/api/generator/strategies/2/research'
            actual, prior = await client.get(path), await old.get(path)
            assert (actual.status_code, actual.content) == (prior.status_code, prior.content) == (404, b'{"detail":"Not Found"}')
            response = await client.get('/api/generator/strategies/1/research')
            assert response.status_code == 200
            assert response.json()['strategy_id'] == 1
            assert (await client.get('/api/generator/strategies/999/research')).status_code == 404
        assert conn.total_changes == before
    finally:
        await db.close()


def test_projection_does_not_import_external_authorities():
    from backend.generator.research_record import build_candidate_research_record
    before = set(sys.modules)
    build_candidate_research_record({}, {}, {}, {})
    assert not any(name.startswith(('backend_nautilus.campaign', 'backend_nautilus.analysis', 'backend_nautilus.backtest.engine_runner')) for name in set(sys.modules) - before)
