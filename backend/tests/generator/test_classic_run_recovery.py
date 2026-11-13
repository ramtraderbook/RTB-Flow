"""Restart reconciliation through the public API and isolated SQLite storage."""
import pytest
import pytest_asyncio
import asyncio
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from backend.api import generator_routes as routes
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest_asyncio.fixture
async def context(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    run = LLMRunConfig(run_id='llm_old', source='web', strategy_brief='order flow',
                       indicator_filters={'modules': ['general']}, date_from='2026-01-01',
                       date_to='2026-01-03', max_iterations=2, status='in_progress')
    await storage.save_llm_run(run)
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_llm_start_lock', asyncio.Lock())
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_current_task', None)
    app = FastAPI()
    app.include_router(routes.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test/api/generator') as client:
        yield client, storage
    await db.close()


@pytest.mark.asyncio
async def test_missing_identity_visible_and_duplicate_start_rejected(context):
    client, storage = context
    before = await storage.get_run_detail('llm_old')
    response = await client.get('llm/runs/active')
    assert response.status_code == 200
    assert response.json() == {'active': False, 'run_id': 'llm_old', 'status': 'in_progress',
                               'run_type': 'llm', 'worker_liveness': 'unknown'}
    response = await client.post('llm/runs', json={'strategy_brief': 'order flow'})
    assert response.status_code == 409
    assert 'llm_old' in response.json()['detail']
    assert (await client.delete('llm/runs/llm_old')).status_code == 409
    assert (await client.post('llm/runs/llm_old/pause')).status_code == 409
    assert await storage.get_run_detail('llm_old') == before


@pytest.mark.asyncio
@pytest.mark.parametrize('liveness,active', [('alive', True), ('unknown', False)])
async def test_owned_or_ambiguous_worker_remains_unchanged(context, monkeypatch, liveness, active):
    client, storage = context
    await storage.record_worker_launch('llm_old', 'a' * 32)
    await storage.record_worker_handshake('llm_old', 'a' * 32)
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *a: liveness)
    before = await storage.get_run_detail('llm_old')
    response = await client.get('llm/runs/active')
    assert response.status_code == 200
    assert response.json()['worker_liveness'] == liveness
    assert response.json()['active'] is active
    assert response.json()['run_id'] == 'llm_old'
    response = await client.post('llm/runs', json={'strategy_brief': 'order flow'})
    assert response.status_code == 409
    assert await storage.get_run_detail('llm_old') == before


@pytest.mark.asyncio
async def test_proven_dead_marks_interrupted_without_losing_results(context, monkeypatch):
    client, storage = context
    await storage.record_worker_launch('llm_old', 'b' * 32)
    await storage.record_worker_handshake('llm_old', 'b' * 32)
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *a: 'dead')
    await storage.upsert_llm_iteration_early('llm_old', 1, 'backtesting', 'retained')
    iterations = await storage.get_run_iterations('llm_old')
    response = await client.get('llm/runs/active')
    assert response.status_code == 200
    assert response.json() == {'active': False, 'run_id': None, 'status': None}
    row = await storage.get_run_detail('llm_old')
    assert row['status'] == 'error'
    assert 'interrupted' in row['error_message'].lower()
    assert await storage.get_run_iterations('llm_old') == iterations


@pytest.mark.asyncio
async def test_unhandshaken_launch_is_unknown_even_if_probe_claims_dead(context, monkeypatch):
    client, storage = context
    await storage.record_worker_launch('llm_old', 'c' * 32)
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *a: 'dead')
    before = await storage.get_run_detail('llm_old')
    response = await client.get('llm/runs/active')
    assert response.status_code == 200
    assert response.json()['worker_liveness'] == 'unknown'
    assert await storage.get_run_detail('llm_old') == before


def test_lease_identity_mismatch_is_unknown(tmp_path):
    from backend.generator.run_recovery import probe_worker, lease_path
    path = lease_path(str(tmp_path / 'db.sqlite'), 'd' * 32)
    path.write_text('different owner', encoding='ascii')
    assert probe_worker(str(tmp_path / 'db.sqlite'), 'd' * 32) == 'unknown'


def test_real_lease_boundary(tmp_path):
    from backend.generator.run_recovery import create_lease, probe_worker
    db = str(tmp_path / 'db.sqlite')
    nonce = 'e' * 32
    lease = create_lease(db, nonce)
    try:
        assert probe_worker(db, nonce) == 'alive'
    finally:
        lease.close()
    assert probe_worker(db, nonce) == 'dead'


@pytest.mark.asyncio
async def test_legacy_nonweb_identity_is_not_assumed_dead(context):
    client, storage = context
    await storage._db._conn.execute("UPDATE generator_runs SET source='cli' WHERE run_id='llm_old'")
    await storage._db._conn.commit()
    before = await storage.get_run_detail('llm_old')
    response = await client.get('llm/runs/active')
    assert response.status_code == 200
    assert response.json()['worker_liveness'] == 'unknown'
    assert await storage.get_run_detail('llm_old') == before


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint,payload', [
    ('run', {}), ('run-manual', {'yaml_content': 'name: example'}),
])
@pytest.mark.parametrize('liveness', ['alive', 'unknown'])
async def test_crossmode_start_rejects_recovered_owner(context, monkeypatch, endpoint, payload, liveness):
    client, storage = context
    await storage.record_worker_launch('llm_old', 'f' * 32)
    await storage.record_worker_handshake('llm_old', 'f' * 32)
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *a: liveness)
    spawn = MagicMock()
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    monkeypatch.setattr(routes, '_get_engine', lambda: (_ for _ in ()).throw(HTTPException(418, 'unexpected launch')))
    before = await storage.get_run_detail('llm_old')
    response = await client.post(endpoint, json=payload)
    assert response.status_code == 409
    assert response.json() == {'detail': f'Run LLM llm_old no reconciliado (worker {liveness}); no se puede iniciar otro run.'}
    assert await storage.get_run_detail('llm_old') == before
    spawn.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint,payload', [
    ('run', {}), ('run-manual', {'yaml_content': 'name: example'}),
])
async def test_crossmode_uses_same_start_lock(context, endpoint, payload):
    client, _ = context
    async with routes._llm_start_lock:
        task = asyncio.create_task(client.post(endpoint, json=payload))
        await asyncio.sleep(0.02)
        assert not task.done()
    response = await task
    assert response.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint,payload', [
    ('run', {}), ('run-manual', {'yaml_content': 'name: example'}),
])
async def test_crossmode_without_owner_reaches_existing_preflight(context, monkeypatch, endpoint, payload):
    client, storage = context
    await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id='llm_old'")
    await storage._db._conn.commit()
    before = await storage.get_run_detail('llm_old')
    monkeypatch.setattr(routes, '_get_engine', lambda: MagicMock())
    monkeypatch.setattr(routes, '_validate_manual_yaml_or_raise', lambda _: None)
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: (_ for _ in ()).throw(HTTPException(400, 'existing preflight')))
    response = await client.post(endpoint, json=payload)
    assert response.status_code == 400
    assert response.json() == {'detail': 'existing preflight'}
    assert await storage.get_run_detail('llm_old') == before


def mock_launch_dependencies(monkeypatch, tmp_path):
    engine = MagicMock()
    engine.data_dir = str(tmp_path)
    engine.combinator.generate_auto.return_value = [{'name': 'synthetic'}]
    monkeypatch.setattr(routes, '_get_engine', lambda: engine)
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **kw: None)
    monkeypatch.setattr(routes, '_validate_manual_yaml_or_raise', lambda _: None)
    monkeypatch.setattr(routes, 'load_semantic_catalog', lambda: {})
    monkeypatch.setattr(routes, '_partition_screenable_strategies', lambda strategies, **kw: (strategies, 0, [], 0))
    monkeypatch.setattr(routes, 'build_allowed_catalog_from_registry', lambda **kw: {})
    monkeypatch.setattr(routes, '_resolve_llm_logs_root', lambda: str(tmp_path))
    monkeypatch.setattr(routes, '_milestone_coordinator', MagicMock())
    monkeypatch.setattr(routes, 'run_milestone_recovery_pass', AsyncMock(return_value=[]))
    proc = MagicMock(pid=1234)
    proc.wait.return_value = 0
    proc.poll.return_value = None
    launch = MagicMock(return_value=(proc, 'synthetic.log'))
    popen = MagicMock(return_value=proc)
    monkeypatch.setattr(routes, '_launch_nautilus_worker', launch)
    monkeypatch.setattr(routes.subprocess, 'Popen', popen)
    return launch, popen


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint,payload,mode', [
    ('run', {}, 'nautilus_auto'),
    ('run-manual', {'yaml_content': 'name: example'}, 'nautilus_manual'),
])
async def test_healthy_crossmode_start_spawns_once(context, monkeypatch, tmp_path, endpoint, payload, mode):
    client, storage = context
    await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id='llm_old'")
    await storage._db._conn.commit()
    launch, popen = mock_launch_dependencies(monkeypatch, tmp_path)
    response = await client.post(endpoint, json=payload)
    assert response.status_code == 200
    body = response.json()
    expected = {'run_id': body['run_id'], 'status': 'started', 'mode': mode, 'subprocess_pid': 1234}
    if mode == 'nautilus_auto':
        expected.update(total_strategies=1, semantic_violations=0)
    assert body == expected
    launch.assert_called_once()
    popen.assert_not_called()
    await routes._current_task


@pytest.mark.asyncio
async def test_dead_owner_does_not_block_new_auto(context, monkeypatch, tmp_path):
    client, storage = context
    await storage.record_worker_launch('llm_old', '1' * 32)
    await storage.record_worker_handshake('llm_old', '1' * 32)
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *args: 'dead')
    launch, _ = mock_launch_dependencies(monkeypatch, tmp_path)
    response = await client.post('run', json={})
    assert response.status_code == 200
    assert response.json()['status'] == 'started'
    assert (await storage.get_run_detail('llm_old'))['status'] == 'error'
    launch.assert_called_once()
    task = routes._current_task
    if task is not None:
        await task


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint,run_type', [('llm/runs', 'llm'), ('llm/milestones', 'milestone')])
async def test_healthy_llm_and_milestone_public_starts(context, monkeypatch, tmp_path, endpoint, run_type):
    client, storage = context
    await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id='llm_old'")
    await storage._db._conn.commit()
    launch, popen = mock_launch_dependencies(monkeypatch, tmp_path)
    payload = {'strategy_brief': 'order flow', 'run_config': {'indicator_filters': {'modules': ['general']}}}
    response = await client.post(endpoint, json=payload)
    assert response.status_code == 200
    body = response.json()
    expected = {'run_id': body['run_id'], 'status': 'started', 'run_type': run_type,
                'milestone_state': 'GENERATING' if run_type == 'milestone' else None,
                'max_iterations': 25, 'direction': 'BOTH', 'backtest_mode': 'fast',
                'subprocess_pid': 1234}
    if run_type == 'milestone':
        expected['request_id'] = body['request_id']
    assert body == expected
    popen.assert_called_once()
    launch.assert_not_called()
    await routes._current_task
    if run_type == 'milestone':
        await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id=?", (body['run_id'],))
        await storage._db._conn.commit()
        second = await client.post(endpoint, json=payload)
        assert second.status_code == 200
        assert second.json()['status'] == 'started'
        assert second.json()['run_id'] != body['run_id']
        assert second.json()['request_id'] != body['request_id']
        assert popen.call_count == 2
        await routes._current_task


@pytest.mark.asyncio
async def test_milestone_is_not_reclassified(context):
    client, storage = context
    conn = storage._db._conn
    await conn.execute("INSERT INTO generator_milestones (run_id,state,created_at,updated_at) VALUES ('llm_old','GENERATING','now','now')")
    await conn.commit()
    before = await storage.get_run_detail('llm_old')
    response = await client.get('llm/runs/active')
    assert response.status_code == 200
    assert response.json()['run_type'] == 'milestone'
    assert response.json()['milestone_state'] == 'GENERATING'
    assert await storage.get_run_detail('llm_old') == before
