import json
import threading
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI

import backend.api.generator_routes as routes
from backend.generator.screening_priority import canonical_yaml_sha256
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest.mark.asyncio
async def test_registry_and_comparison_are_read_only(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, '_RESULTS_DIR', tmp_path / 'results')
    db = Database(str(tmp_path / 'registry.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        conn = db._conn
        for run, fee in [('a', 0.1), ('b', 0.2)]:
            config = {'date_from': '2026-01-01', 'date_to': '2026-01-02', 'taker_fee': fee, 'designer': {'provider': 'p', 'model': 'm'}, 'admission_sha256': 'persisted'}
            await conn.execute('INSERT INTO generator_runs (run_id,status,mode,config_json,created_at) VALUES (?,\'completed\',\'auto\',?,\'now\')', (run, json.dumps(config)))
            fitness = {'replay_approval': {'verdict': 'REJECTED', 'nautilus_run_id': 'replay'}} if run == 'a' else {}
            await conn.execute('INSERT INTO generator_strategies (run_id,strategy_name,direction,yaml_content,passes_filters,fitness_json,created_at) VALUES (?,\'s\',\'LONG\',\'name: s\',1,?,\'now\')', (run, json.dumps(fitness)))
            await conn.execute('INSERT INTO llm_iterations (run_id,iteration,strategy_name,created_at,outcome) VALUES (?,1,\'s\',\'now\',\'pass\')', (run,))
        await conn.commit()
        await conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        before = conn.total_changes
        before_bytes = (tmp_path / 'registry.sqlite').read_bytes()
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI(); app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/api/generator/runs/a/experiment')
            assert response.status_code == 200
            record = response.json()
            assert record['filters']['min_trades'] == 'unknown'
            assert record['identity']['admission_sha256'] == 'persisted'
            assert record['economics']['taker_fee'] == 0.1
            assert record['economics']['maker_fee'] == 'unknown'
            assert record['counts']['iterations'] == 1
            assert record['counts']['outcomes'] == {'pass': 1}
            assert record['strategies'][0]['yaml_sha256'] == canonical_yaml_sha256('name: s')
            assert record['strategies'][0]['replay_approval']['verdict'] == 'REJECTED'
            compare = await client.get('/api/generator/experiments/compare?runs=a,b')
            assert compare.status_code == 200
            assert compare.json()['differences']['economics.taker_fee'] == {'a': 0.1, 'b': 0.2}
            assert compare.json()['shared_strategy_hashes'] == [canonical_yaml_sha256('name: s')]
            assert record['identity']['request_payload_sha256'] == 'unknown'
            assert record['prompt']['instruction_sha256'] == 'unknown'
            assert (await client.get('/api/generator/runs/missing/experiment')).status_code == 404
            assert (await client.get('/api/generator/experiments/compare?runs=a,missing')).status_code == 404
            for query in ['', 'a', 'a,a', 'a,,b', 'a,b,c,d,e,f']:
                assert (await client.get('/api/generator/experiments/compare', params={'runs': query})).status_code == 400
        assert conn.total_changes == before
        assert (tmp_path / 'registry.sqlite').read_bytes() == before_bytes
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_filters_and_bounded_isolated_receipts(tmp_path, monkeypatch):
    db_path = tmp_path / 'bounded.sqlite'
    db = Database(str(db_path))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        conn = db._conn
        for run, config in [('a', {'fitness_targets': {'min_pf': 1.2, 'min_trades': 0}, 'min_win_rate': 45}), ('b', {'fitness_targets': {'min_pf': 1.5}})]:
            await conn.execute("INSERT INTO generator_runs (run_id,status,mode,config_json,created_at) VALUES (?, 'completed','auto',?,'now')", (run, json.dumps(config)))
            for name in ('ok', 'broken', 'other'):
                await conn.execute("INSERT INTO generator_strategies (run_id,strategy_name,direction,yaml_content,passes_filters,created_at) VALUES (?,?,'LONG','name: x',1,'now')", (run, name))
        await conn.commit()
        await conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        before = db_path.read_bytes()
        changes = conn.total_changes
        queries = []
        await conn.set_trace_callback(queries.append)
        main_thread = threading.get_ident()
        def check(stem, **kwargs):
            assert threading.get_ident() != main_thread
            if stem == 'broken':
                raise RuntimeError('receipt exploded')
        monkeypatch.setattr(routes, '_storage', storage)
        monkeypatch.setattr(routes, '_RESULTS_DIR', tmp_path / 'results')
        app = FastAPI(); app.include_router(routes.router)
        with patch('backend_nautilus.live.robustness_gate.check_robustness_receipt', side_effect=check):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.get('/api/generator/runs/a/experiment')
                assert response.status_code == 200
                record = response.json()
                assert record['filters']['fitness_targets']['min_pf'] == 1.2
                assert record['filters']['fitness_targets']['min_trades'] == 0
                assert record['filters']['min_win_rate'] == 45
                assert record['filters']['max_drawdown_pct'] == 'unknown'
                states = {s['name']: s['robustness'] for s in record['strategies']}
                assert states['ok']['fase_c'] == 'validated'
                assert states['broken']['fase_c'] == 'error'
                assert states['broken']['reason']
                selects = [q for q in queries if q.lstrip().upper().startswith('SELECT')]
                assert len(selects) == 5
                queries.clear()
                response = await client.get('/api/generator/experiments/compare?runs=a,b')
                assert response.status_code == 200
                differences = response.json()['differences']
                assert differences['filters.fitness_targets.min_pf'] == {'a': 1.2, 'b': 1.5}
                assert differences['filters.fitness_targets.min_trades'] == {'a': 0, 'b': 'unknown'}
                assert differences['filters.min_win_rate'] == {'a': 45, 'b': 'unknown'}
                assert len([q for q in queries if q.lstrip().upper().startswith('SELECT')]) == 10
        assert conn.total_changes == changes
        assert db_path.read_bytes() == before
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_robustness_and_strategy_comparison(tmp_path, monkeypatch):
    from backend_nautilus.live.robustness_gate import RobustnessReceiptRejected

    db_path = tmp_path / 'evidence.sqlite'
    results = tmp_path / 'results'
    results.mkdir()
    monkeypatch.setattr(routes, '_RESULTS_DIR', results)
    db = Database(str(db_path))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        conn = db._conn
        for run in ('a', 'b'):
            await conn.execute("INSERT INTO generator_runs (run_id,status,mode,config_json,created_at) VALUES (?, 'completed','auto','{}','now')", (run,))
        for run, name, text, verdict in [
            ('a', 'valid', 'name: shared', 'APPROVED'),
            ('b', 'rejected', 'name: shared', 'REJECTED'),
            ('a', 'stale', 'name: only_a', None),
            ('b', 'absent', 'name: only_b', None),
        ]:
            fitness = {'replay_approval': {'verdict': verdict}} if verdict else {}
            await conn.execute("INSERT INTO generator_strategies (run_id,strategy_name,direction,yaml_content,passes_filters,fitness_json,created_at) VALUES (?,?,'LONG',?,1,?,'now')", (run, name, text, json.dumps(fitness)))
        await conn.commit()
        for stem in ('rejected', 'stale'):
            folder = results / f'scenarios_{stem}_1'
            folder.mkdir()
            (folder / 'scenarios.json').write_text('{}')

        def check(stem, **kwargs):
            assert kwargs['results_root'] == str(results)
            if stem == 'valid':
                return None
            raise RobustnessReceiptRejected('rejected', strategy=stem, lane='production-save', best_verdict=None,
                bound_fresh_verdicts=('REJECT',) if stem == 'rejected' else (), max_age_days=30, rerun_cmd='')

        await conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        before = db_path.read_bytes()
        changes = conn.total_changes
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI(); app.include_router(routes.router)
        with patch('backend_nautilus.live.robustness_gate.check_robustness_receipt', side_effect=check):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                a = (await client.get('/api/generator/runs/a/experiment')).json()
                b = (await client.get('/api/generator/runs/b/experiment')).json()
                for record, expected in [(a, {'valid': 'validated', 'stale': 'stale_or_unbound'}), (b, {'rejected': 'rejected', 'absent': 'missing'})]:
                    for strategy in record['strategies']:
                        assert strategy['robustness'] == {'fase_c': expected[strategy['name']], 'wfo_oos': 'missing', 'dsr': 'missing', 'pbo': 'missing'}
                response = await client.get('/api/generator/experiments/compare?runs=a,b')
                assert response.status_code == 200
                pair = response.json()['strategy_comparisons'][0]
                assert pair['only_a'] == [canonical_yaml_sha256('name: only_a')]
                assert pair['only_b'] == [canonical_yaml_sha256('name: only_b')]
                shared = pair['shared'][0]
                assert shared['yaml_sha256'] == canonical_yaml_sha256('name: shared')
                assert shared['differences']['replay_verdict'] == {'a': ['APPROVED'], 'b': ['REJECTED']}
                assert shared['differences']['robustness.fase_c'] == {'a': ['validated'], 'b': ['rejected']}
        assert conn.total_changes == changes
        assert db_path.read_bytes() == before
    finally:
        await db.close()
