import builtins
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
    assert build_candidate_research_record({'yaml_content': ''}, {}, {}, {})['yaml']['raw_sha256'] == hashlib.sha256(b'').hexdigest()
    for verdict in ('APPROVED', 'REJECTED'):
        facts = {'result_class': 'VALIDATED', 'approval': verdict}
        assert build_candidate_research_record(row, {}, {}, facts)['fresh_replay']['approval'] == verdict
    mismatch = build_candidate_research_record(row, {}, {}, {'result_class': 'VALIDATED', 'approval': 'APPROVED', 'raw_yaml_sha256': 'incorrect'})
    assert mismatch['fresh_replay']['hash_mismatch'] is True
    assert mismatch['fresh_replay']['approval'] == 'INVALIDATED_BY_MISMATCH'
    assert mismatch['fresh_replay']['persisted_approval'] == 'APPROVED'
    assert mismatch['fresh_replay']['yaml_binding'] == 'MISMATCH'
    verified = build_candidate_research_record(row, {}, {}, {'result_class': 'VALIDATED', 'approval': 'APPROVED', 'raw_yaml_sha256': record['yaml']['raw_sha256']})
    assert verified['fresh_replay']['yaml_binding'] == 'VERIFIED'
    unverified = build_candidate_research_record(row, {}, {}, {'result_class': 'VALIDATED', 'approval': 'APPROVED'})
    assert unverified['fresh_replay']['yaml_binding'] == 'UNVERIFIED'
    assert unverified['fresh_replay']['approval'] == 'APPROVED'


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


@pytest.mark.asyncio
async def test_restart_replay_and_persisted_flag(tmp_path, monkeypatch):
    path = tmp_path / 'restart.sqlite'
    db = Database(str(path)); await db.connect()
    try:
        storage = GeneratorStorage(db); await storage.initialize()
        conn = db._conn
        config = {'designer': {'features': {'research_record_v1': True}}, 'date_from': '2026-01-01', 'date_to': '2026-01-02'}
        await conn.execute("INSERT INTO generator_runs (run_id,status,mode,config_json,created_at) VALUES ('r','completed','llm',?,'now')", (json.dumps(config),))
        await conn.execute("INSERT INTO generator_strategies (run_id,strategy_name,direction,yaml_content,passes_filters,result_class,fitness_json,created_at) VALUES ('r','s','LONG','name: s',1,'SCREENING','{}','now')")
        await conn.commit()
        monkeypatch.setattr(routes, '_storage', storage)
        monkeypatch.setattr(routes, '_get_engine', lambda: pytest.fail('runner called'))
        monkeypatch.setattr(routes, '_classify_robustness', lambda *a: pytest.fail('robustness called'))
        before_modules = set(sys.modules)
        for module_name, functions in {
            'backend_nautilus.backtest.engine_runner': ('run_replay_loop',),
            'backend_nautilus.backtest.l2_runner': ('run_l2_replay', 'run_validated_l2_replay'),
            'backend_nautilus.live.robustness_gate': ('check_robustness_receipt',),
        }.items():
            module = sys.modules.get(module_name)
            if module is not None:
                for function in functions:
                    if hasattr(module, function):
                        monkeypatch.setattr(module, function, lambda *a, **kw: pytest.fail('external runner called'))
        original_import = builtins.__import__
        def guarded_import(name, *args, **kwargs):
            if name.startswith(('backend_nautilus.campaign', 'backend_nautilus.analysis', 'backend_nautilus.backtest.engine_runner', 'backend_nautilus.live.robustness')):
                pytest.fail('forbidden import: ' + name)
            return original_import(name, *args, **kwargs)
        monkeypatch.setattr(builtins, '__import__', guarded_import)
        app = FastAPI(); app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            first = await client.get('/api/generator/strategies/1/research')
            assert first.status_code == 200
            assert first.json()['fresh_replay']['yaml_binding'] == 'UNVERIFIED'
            await db.close()
            db = Database(str(path)); await db.connect()
            storage = GeneratorStorage(db); monkeypatch.setattr(routes, '_storage', storage)
            again = await client.get('/api/generator/strategies/1/research')
            assert again.json() == first.json()
            receipt = {'source': 'fresh_replay', 'nautilus_run_id': 'n', 'verdict': 'APPROVED', 'raw_yaml_sha256': 'bad', 'date_from': '2026-01-01', 'date_to': '2026-01-02'}
            await storage.record_strategy_promotion(1, 'n', receipt)
            second = await client.get('/api/generator/strategies/1/research')
            assert second.json()['fresh_replay']['approval'] == 'INVALIDATED_BY_MISMATCH'
            assert second.json()['fresh_replay']['persisted_approval'] == 'APPROVED'
            blocked = await client.get('/api/generator/strategies/1/research/export-manifest')
            assert (blocked.status_code, blocked.json()) == (409, {'detail': 'yaml_binding_mismatch'})
            assert second.json()['fresh_replay']['yaml_binding'] == 'MISMATCH'
            config['designer']['features']['research_record_v1'] = False
            await db._conn.execute('UPDATE generator_runs SET config_json=? WHERE run_id=?', (json.dumps(config), 'r')); await db._conn.commit()
            disabled = await client.get('/api/generator/strategies/1/research')
            assert (disabled.status_code, disabled.content) == (404, b'{"detail":"Not Found"}')
        assert not any(name.startswith(('backend_nautilus.campaign', 'backend_nautilus.analysis', 'backend_nautilus.backtest.engine_runner', 'backend_nautilus.live.robustness')) for name in set(sys.modules) - before_modules)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_verified_milestone_export_is_read_only(tmp_path, monkeypatch):
    from backend.generator.screening_priority import canonical_yaml_sha256
    db = Database(str(tmp_path / 'milestone.sqlite')); await db.connect()
    try:
        storage = GeneratorStorage(db); await storage.initialize()
        conn = db._conn
        config = {'designer': {'features': {'research_record_v1': True}}}
        await conn.execute("INSERT INTO generator_runs (run_id,status,mode,config_json,created_at) VALUES ('r','completed','llm',?,'now')", (json.dumps(config),))
        await conn.execute("INSERT INTO generator_strategies (run_id,strategy_name,direction,yaml_content,passes_filters,result_class,created_at) VALUES ('r','s','LONG','name: s',1,'SCREENING','now')")
        raw = hashlib.sha256(b'name: s').hexdigest()
        body = {'accepted': True, 'result_class': 'VALIDATED', 'artifact_hashes': {'strategy.yaml': raw}}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        receipt = {**body, 'receipt_sha256': digest}
        binding = {'yaml_sha256': canonical_yaml_sha256('name: s')}
        await conn.execute("INSERT INTO fresh_validation_attempts (attempt_id,run_id,rank,attempt_no,strategy_id,status,expected_binding_json,receipt_json,receipt_sha256,created_at) VALUES ('a','r',1,1,1,'ACCEPTED',?,?,?,'now')", (json.dumps(binding), json.dumps(receipt), digest))
        await conn.execute("INSERT INTO validated_candidates (candidate_id,run_id,strategy_id,attempt_id,status,receipt_sha256,created_at) VALUES ('c','r',1,'a','VALIDATED',?,'now')", (digest,))
        await conn.commit()
        changes = conn.total_changes
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI(); app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.get('/api/generator/strategies/1/research')
            assert result.status_code == 200
            assert result.json()['fresh_replay']['yaml_binding'] == 'VERIFIED'
            assert result.json()['fresh_replay']['approval'] == 'MISSING'
        assert conn.total_changes == changes
        await conn.execute("UPDATE generator_runs SET config_json=? WHERE run_id='r'", (json.dumps({'designer': {'features': {'research_record_v1': True}}, 'date_from': '2026-01-01', 'date_to': '2026-01-02'}),))
        await conn.commit()
        classic = {'source': 'fresh_replay', 'nautilus_run_id': 'n', 'verdict': 'APPROVED', 'date_from': '2026-01-01', 'date_to': '2026-01-02'}
        await storage.record_strategy_promotion(1, 'n', classic)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            combined = (await client.get('/api/generator/strategies/1/research')).json()['fresh_replay']
            assert combined['approval'] == 'APPROVED' and combined['yaml_binding'] == 'UNVERIFIED'
        await conn.execute("UPDATE generator_strategies SET fitness_json='{}' WHERE id=1")
        await conn.execute("UPDATE generator_strategies SET yaml_content='name: altered' WHERE id=1")
        await conn.commit()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.get('/api/generator/strategies/1/research')
            assert result.json()['fresh_replay']['yaml_binding'] == 'MISMATCH'
            assert result.json()['fresh_replay']['binding_reason'] != 'UNKNOWN'
            assert (await client.get('/api/generator/strategies/1/research/export-manifest')).status_code == 409
            async def broken(_run): raise AttributeError('bad receipt')
            monkeypatch.setattr(storage, 'get_validated_candidate_export', broken)
            result = await client.get('/api/generator/strategies/1/research')
            assert result.status_code == 200
            assert result.json()['fresh_replay']['yaml_binding'] == 'MISMATCH'
            assert result.json()['fresh_replay']['binding_reason'] == 'AttributeError'
            await conn.execute("UPDATE generator_runs SET config_json=? WHERE run_id='r'", (json.dumps({'designer': {'features': {'research_record_v1': True}}, 'date_from': '2026-01-01', 'date_to': '2026-01-02'}),))
            await conn.commit()
            classic = {'source': 'fresh_replay', 'nautilus_run_id': 'n', 'verdict': 'APPROVED', 'date_from': '2026-01-01', 'date_to': '2026-01-02'}
            await storage.record_strategy_promotion(1, 'n', classic)
            combined = (await client.get('/api/generator/strategies/1/research')).json()['fresh_replay']
            assert combined['approval'] == 'APPROVED' and combined['yaml_binding'] == 'UNVERIFIED'
            await conn.execute("UPDATE generator_strategies SET fitness_json='{}' WHERE id=1")
            await conn.execute("UPDATE validated_candidates SET strategy_id=2 WHERE candidate_id='c'"); await conn.commit()
            other = (await client.get('/api/generator/strategies/1/research')).json()['fresh_replay']
            assert other['result_class'] == 'UNKNOWN' and other['approval'] == 'MISSING'
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_manifest_projects_persisted_is_economics_and_exact_yaml(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'manifest.sqlite')); await db.connect()
    try:
        storage = GeneratorStorage(db); await storage.initialize()
        conn = db._conn
        config = {'designer': {'features': {'research_record_v1': True}}, 'date_from': '2026-01-01', 'date_to': '2026-01-05', 'initial_capital': 500, 'leverage': 2, 'taker_fee': 0.00055, 'oos_date_from': '2030-01-01', 'api_token': 'do-not-export'}
        for run, cfg in [('on', config), ('off', {})]:
            await conn.execute("INSERT INTO generator_runs (run_id,status,mode,config_json,created_at) VALUES (?,'completed','llm',?,'now')", (run, json.dumps(cfg)))
            await conn.execute("INSERT INTO generator_strategies (run_id,strategy_name,direction,yaml_content,passes_filters,result_class,fitness_json,created_at) VALUES (?,'s','LONG',?,1,'SCREENING',?, 'now')", (run, 'name: s\r\n', json.dumps({'screening_evidence': {'eligible': True}})))
        await conn.commit(); changes = conn.total_changes
        monkeypatch.setattr(routes, '_storage', storage)
        before = set(sys.modules)
        app = FastAPI(); app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            manifest = await client.get('/api/generator/strategies/1/research/export-manifest')
            yaml_response = await client.get('/api/generator/strategies/1/yaml')
            assert manifest.status_code == 200 and yaml_response.status_code == 200
            data = manifest.json()
            assert data['schema_version'] == 1
            assert data['artifact_kind'] == 'generator_transfer_artifact_not_campaign_approval'
            assert data['generated_by'] == 'generator_llm'
            assert data['strategy_id'] == 1 and data['run_id'] == 'on'
            assert data['yaml_raw_sha256'] == hashlib.sha256(yaml_response.content).hexdigest()
            assert data['canonical_sha256'] != 'UNKNOWN'
            assert data['yaml_binding'] == 'UNVERIFIED'
            assert data['fresh_replay'] == {'result_class': 'UNKNOWN', 'approval': 'MISSING'}
            assert data['window'] == {'date_from': '2026-01-01', 'date_to': '2026-01-05'}
            assert data['economics']['initial_capital'] == 500 and data['economics']['taker_fee'] == 0.00055
            assert '2030-01-01' not in manifest.text and 'do-not-export' not in manifest.text
            off = await client.get('/api/generator/strategies/2/research/export-manifest')
            assert (off.status_code, off.content) == (404, b'{"detail":"Not Found"}')
            assert (await client.get('/api/generator/strategies/999/research/export-manifest')).status_code == 404
        assert changes == conn.total_changes
        assert not any(name.startswith('backend_nautilus.campaign') for name in set(sys.modules) - before)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_receipt_authority_window_audit_and_manifest(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'authority.sqlite')); await db.connect()
    try:
        storage = GeneratorStorage(db); await storage.initialize(); conn = db._conn
        config = {'designer': {'features': {'research_record_v1': True}}, 'date_from': '2026-01-01', 'date_to': '2026-01-02', 'initial_capital': 100, 'fees_pct': 0.1}
        await conn.execute("INSERT INTO generator_runs (run_id,status,mode,config_json,created_at) VALUES ('r','completed','llm',?,'now')", (json.dumps(config),))
        await conn.execute("INSERT INTO generator_strategies (run_id,strategy_name,direction,yaml_content,passes_filters,result_class,iteration_number,fitness_json,created_at) VALUES ('r','s','LONG','name: s',1,'VALIDATED',1,'{}','now')")
        audit = {'hypothesis_card': {'card': {'thesis_id': 'h', 'archetype': 'a', 'provenance': {'planner_template_version': 'v42'}}, 'fingerprint': 'f'}}
        await conn.execute("INSERT INTO llm_iterations (run_id,iteration,strategy_name,created_at,llm_audit_json) VALUES ('r',1,'s','now',?)", (json.dumps(audit),))
        await conn.commit(); monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI(); app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            async def fetch(): return (await client.get('/api/generator/strategies/1/research')).json()
            base = await fetch()
            assert base['research']['prompt_version'] == 'v42' and base['hypothesis_id'] == 'h'
            assert base['screening']['result_class'] == 'UNKNOWN' and base['fresh_replay']['result_class'] == 'UNKNOWN'
            good = {'source': 'fresh_replay', 'nautilus_run_id': 'n', 'verdict': 'APPROVED', 'date_from': '2026-01-01', 'date_to': '2026-01-02', 'economics': {'fees_pct': 0.25}}
            for patch in ({'source': 'other'}, {'nautilus_run_id': 'other'}, {'date_from': '2025-01-01'}):
                await conn.execute('UPDATE generator_strategies SET fitness_json=? WHERE id=1', (json.dumps({'promoted_to_nautilus_run_id': 'n', 'replay_approval': {**good, **patch}}),)); await conn.commit()
                assert (await fetch())['fresh_replay']['result_class'] == 'UNKNOWN'
            await storage.record_strategy_promotion(1, 'n', good)
            manifest = (await client.get('/api/generator/strategies/1/research/export-manifest')).json()
            assert manifest['nautilus_run_id'] == 'n'
            assert manifest['candidate_id'] == manifest['attempt_id'] == manifest['receipt_sha256'] == 'UNKNOWN'
            assert manifest['economics']['fees_pct'] == 0.25
    finally:
        await db.close()


def test_projection_does_not_import_external_authorities():
    from backend.generator.research_record import build_candidate_research_record
    before = set(sys.modules)
    build_candidate_research_record({}, {}, {}, {})
    assert not any(name.startswith(('backend_nautilus.campaign', 'backend_nautilus.analysis', 'backend_nautilus.backtest.engine_runner')) for name in set(sys.modules) - before)
