"""Restart reconciliation through the public API and isolated SQLite storage."""
import pytest
import pytest_asyncio
import asyncio
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from backend.tests.generator.holdout_oi_test_helpers import seed_holdout_oi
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
async def test_jd_a_001_classic_delete_rejects_owned_run(context, monkeypatch):
    client, storage = context
    await storage.record_worker_launch('llm_old', 'a' * 32)
    await storage.record_worker_handshake('llm_old', 'a' * 32)
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *args: 'alive')
    spawn = MagicMock()
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    before = await storage.get_run_detail('llm_old')
    response = await client.delete('runs/llm_old')
    assert response.status_code == 409
    assert response.json() == {'detail': "No se puede eliminar el run 'llm_old': worker activo o desconocido."}
    assert await storage.get_run_detail('llm_old') == before
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_jd_b_001_explicit_resolution(context, monkeypatch):
    client, storage = context
    await storage.record_worker_launch('llm_old', 'b' * 32)
    await storage.record_worker_handshake('llm_old', 'b' * 32)
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *args: 'alive')
    spawn = MagicMock()
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    before = await storage.get_run_detail('llm_old')
    response = await client.post('llm/runs/llm_old/resolve-interrupted')
    assert response.status_code == 409
    assert 'live' in response.json()['detail'].lower()
    assert await storage.get_run_detail('llm_old') == before
    spawn.assert_not_called()
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *args: 'unknown')
    response = await client.post('llm/runs/llm_old/resolve-interrupted')
    assert response.status_code == 200
    assert response.json() == {'run_id': 'llm_old', 'status': 'interrupted'}
    assert (await storage.get_run_detail('llm_old'))['status'] == 'interrupted'
    assert (await client.post('llm/runs/llm_old/resolve-interrupted')).json() == response.json()
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_duplicate_worker_cannot_fail_live_owner(context, monkeypatch, tmp_path):
    from backend.generator import worker
    from backend.generator.run_recovery import create_lease
    _, storage = context
    nonce = '7' * 32
    await storage.record_worker_launch('llm_old', nonce)
    lease = create_lease(storage._db._path, nonce)
    try:
        await storage.record_worker_handshake('llm_old', nonce)
        before = await storage.get_run_detail('llm_old')
        await worker._run('llm_old', storage._db._path, str(tmp_path), nonce)
        assert await storage.get_run_detail('llm_old') == before
    finally:
        lease.close()


@pytest.mark.asyncio
async def test_jd_b_002_unacquired_lease_failure_preserves_row(context, monkeypatch, tmp_path):
    from backend.generator import worker
    client, storage = context
    nonce = 'c' * 32
    await storage.record_worker_launch('llm_old', nonce)
    monkeypatch.setattr('backend.generator.run_recovery.create_lease', MagicMock(side_effect=OSError('lease failed')))
    spawn = MagicMock()
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    before = await storage.get_run_detail('llm_old')
    await worker._run('llm_old', storage._db._path, str(tmp_path), nonce)
    assert await storage.get_run_detail('llm_old') == before
    await storage._db._conn.execute("UPDATE generator_runs SET status='in_progress', worker_nonce=? WHERE run_id='llm_old'", ('d' * 32,))
    await storage._db._conn.commit()
    before = await storage.get_run_detail('llm_old')
    await worker._run('llm_old', storage._db._path, str(tmp_path), nonce)
    assert await storage.get_run_detail('llm_old') == before
    spawn.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('identity', ['missing', 'unhandshaken'])
async def test_operator_resolves_unknown_identity(context, monkeypatch, identity):
    client, storage = context
    if identity == 'unhandshaken':
        await storage.record_worker_launch('llm_old', '1' * 32)
    spawn = MagicMock()
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    before = await storage.get_run_detail('llm_old')
    active = await client.get('llm/runs/active')
    assert active.json()['worker_liveness'] == 'unknown'
    assert await storage.get_run_detail('llm_old') == before
    response = await client.post('llm/runs/llm_old/resolve-interrupted')
    assert response.status_code == 200
    assert response.json() == {'run_id': 'llm_old', 'status': 'interrupted'}
    assert (await storage.get_run_detail('llm_old'))['status'] == 'interrupted'
    spawn.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('handshaken', [False, True])
async def test_operator_refuses_held_real_lease(context, monkeypatch, handshaken):
    from backend.generator.run_recovery import create_lease
    client, storage = context
    nonce = '2' * 32
    await storage.record_worker_launch('llm_old', nonce)
    if handshaken:
        await storage.record_worker_handshake('llm_old', nonce)
    lease = create_lease(storage._db._path, nonce)
    try:
        spawn = MagicMock()
        monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
        before = await storage.get_run_detail('llm_old')
        response = await client.post('llm/runs/llm_old/resolve-interrupted')
        assert response.status_code == 409
        assert response.json() == {'detail': 'Live worker lease held; no se puede resolver'}
        assert await storage.get_run_detail('llm_old') == before
        spawn.assert_not_called()
    finally:
        lease.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['interrupted', 'completed', 'error', 'stopped'])
async def test_operator_resolution_preserves_terminal_state(context, monkeypatch, status):
    client, storage = context
    await storage._db._conn.execute("UPDATE generator_runs SET status=? WHERE run_id='llm_old'", (status,))
    await storage._db._conn.commit()
    before = await storage.get_run_detail('llm_old')
    spawn = MagicMock()
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    response = await client.post('llm/runs/llm_old/resolve-interrupted')
    assert response.status_code == 200
    assert response.json() == {'run_id': 'llm_old', 'status': status}
    assert await storage.get_run_detail('llm_old') == before
    spawn.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint', ['runs/llm_old', 'llm/runs/llm_old'])
@pytest.mark.parametrize('liveness', ['alive', 'unknown', 'dead'])
async def test_delete_endpoints_agree_on_classic_ownership(context, monkeypatch, endpoint, liveness):
    client, storage = context
    nonce = '3' * 32
    await storage.record_worker_launch('llm_old', nonce)
    await storage.record_worker_handshake('llm_old', nonce)
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *args: liveness)
    spawn = MagicMock()
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    before = await storage.get_run_detail('llm_old')
    response = await client.delete(endpoint)
    if liveness == 'dead':
        assert response.status_code == 200
        assert response.json() == {'run_id': 'llm_old', 'status': 'deleted'}
        assert await storage.get_run_detail('llm_old') is None
    else:
        assert response.status_code == 409
        assert response.json() == {'detail': "No se puede eliminar el run 'llm_old': worker activo o desconocido."}
        assert await storage.get_run_detail('llm_old') == before
    spawn.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['rejected', 'replaced', 'mismatch'])
async def test_worker_handshake_failure_is_nonce_conditional(context, monkeypatch, tmp_path, case):
    from backend.generator import worker
    client, storage = context
    nonce = '4' * 32
    await storage.record_worker_launch('llm_old', nonce)
    original = await storage.get_run_detail('llm_old')
    spawn = MagicMock()
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)

    async def reject_handshake(self, run_id, worker_nonce):
        if case == 'replaced':
            await self._db._conn.execute("UPDATE generator_runs SET worker_nonce=? WHERE run_id=?", ('5' * 32, run_id))
            await self._db._conn.commit()
        return False

    monkeypatch.setattr(GeneratorStorage, 'record_worker_handshake', reject_handshake)
    await worker._run('llm_old', storage._db._path, str(tmp_path), '6' * 32 if case == 'mismatch' else nonce)
    after = await storage.get_run_detail('llm_old')
    if case == 'rejected':
        assert after['status'] == 'error'
        assert after['error_message'] == 'Worker handshake rejected'
    elif case == 'replaced':
        original['worker_nonce'] = '5' * 32
        assert after == original
    else:
        assert after == original
    spawn.assert_not_called()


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
async def test_retry_race_returns_conflict_not_server_error(context, monkeypatch, tmp_path):
    from backend.tests.generator.strategy_intent_test_helpers import request_payload
    client, storage = context
    await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id='llm_old'")
    await storage._db._conn.commit()
    _, popen = mock_launch_dependencies(monkeypatch, tmp_path)
    payload = {'strategy_request': request_payload(mode='staged', ambiguities=[])}
    staged = await client.post('llm/runs', json=payload)
    assert staged.status_code == 200
    run_id = staged.json()['run_id']
    nonce = 'a' * 32
    await storage._db._conn.execute("UPDATE generator_runs SET worker_nonce=?, worker_handshake=1 WHERE run_id=?", (nonce, run_id))
    await storage._db._conn.commit()
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *args: 'dead')
    original = storage.record_worker_launch

    async def interleave(candidate, new_nonce):
        poll = await client.get('llm/runs/active')
        assert poll.status_code == 200
        return await original(candidate, new_nonce)

    monkeypatch.setattr(storage, 'record_worker_launch', interleave)
    response = await client.post('llm/runs', json=payload)
    assert response.status_code == 409
    assert response.json() == {'detail': 'worker launch reservation unavailable'}
    assert (await storage.get_run_detail(run_id))['status'] == 'error'
    popen.assert_not_called()


@pytest.mark.asyncio
async def test_terminal_lease_reconciliation_removes_only_unheld_lease(context, monkeypatch):
    from backend.generator import run_recovery
    from backend.generator.run_recovery import create_lease, lease_path
    client, storage = context
    nonce = 'e' * 32
    await storage.record_worker_launch('llm_old', nonce)
    await storage.record_worker_handshake('llm_old', nonce)
    lease = create_lease(storage._db._path, nonce)
    path = lease_path(storage._db._path, nonce)
    await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id='llm_old'")
    await storage._db._conn.commit()
    original = run_recovery.remove_dead_lease
    cleanup = MagicMock(side_effect=original)
    monkeypatch.setattr(run_recovery, 'remove_dead_lease', cleanup)
    try:
        assert (await client.get('llm/runs/active')).status_code == 200
        assert path.exists()
        assert [r['run_id'] for r in await storage.get_recoverable_classic_runs()] == ['llm_old']
        assert (await storage.get_run_detail('llm_old'))['worker_nonce'] == nonce
    finally:
        lease.close()
    assert (await client.get('llm/runs/active')).status_code == 200
    assert not path.exists()
    assert await storage.get_recoverable_classic_runs() == []
    assert (await storage.get_run_detail('llm_old'))['worker_nonce'] is None
    calls = cleanup.call_count
    assert (await client.get('llm/runs/active')).status_code == 200
    assert cleanup.call_count == calls


@pytest.mark.asyncio
async def test_absent_terminal_lease_is_forgotten_without_probing_again(context, monkeypatch):
    from backend.generator import run_recovery
    client, storage = context
    nonce = '8' * 32
    await storage.record_worker_launch('llm_old', nonce)
    await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id='llm_old'")
    await storage._db._conn.commit()
    cleanup = MagicMock(side_effect=run_recovery.remove_dead_lease)
    monkeypatch.setattr(run_recovery, 'remove_dead_lease', cleanup)
    assert (await client.get('llm/runs/active')).status_code == 200
    assert (await storage.get_run_detail('llm_old'))['worker_nonce'] is None
    assert await storage.get_recoverable_classic_runs() == []
    assert (await client.get('llm/runs/active')).status_code == 200
    assert cleanup.call_count == 1


@pytest.mark.asyncio
async def test_worker_clean_completion_cleans_its_lease(context, monkeypatch, tmp_path):
    from backend.generator import worker
    from backend.generator.run_recovery import lease_path
    _, storage = context
    nonce = '9' * 32
    await storage.record_worker_launch('llm_old', nonce)
    summary = MagicMock(stop_reason=None, best_fitness=0, passed_count=0, failed_count=0, total_cost_usd=0)
    engine = MagicMock()
    engine.run_llm = AsyncMock(return_value=summary)
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine', lambda **kwargs: engine)
    import sys
    from types import SimpleNamespace
    monkeypatch.setitem(sys.modules, 'backend.registry_bootstrap', SimpleNamespace(build_backtest_registry=lambda: (MagicMock(), None, None)))
    await worker._run('llm_old', storage._db._path, str(tmp_path), nonce)
    assert (await storage.get_run_detail('llm_old'))['status'] == 'completed'
    assert not lease_path(storage._db._path, nonce).exists()
    engine.run_llm.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_terminal_error_cleans_its_lease(context, tmp_path):
    from backend.generator import worker
    from backend.generator.run_recovery import lease_path
    _, storage = context
    nonce = 'b' * 32
    await storage.record_worker_launch('llm_old', nonce)
    await storage._db._conn.execute("UPDATE generator_runs SET config_json=? WHERE run_id='llm_old'", ('{"use_nautilus": false}',))
    await storage._db._conn.commit()
    await worker._run('llm_old', storage._db._path, str(tmp_path), nonce)
    assert (await storage.get_run_detail('llm_old'))['status'] == 'error'
    assert not lease_path(storage._db._path, nonce).exists()


@pytest.mark.asyncio
async def test_completion_between_probe_and_interruption_cas_is_not_unresolved(context, monkeypatch):
    client, storage = context
    nonce = 'a' * 32
    await storage.record_worker_launch('llm_old', nonce)
    await storage.record_worker_handshake('llm_old', nonce)
    monkeypatch.setattr('backend.generator.run_recovery.probe_worker', lambda *args: 'dead')
    original = storage.mark_worker_interrupted

    async def complete_first(run_id, worker_nonce):
        await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id=?", (run_id,))
        await storage._db._conn.commit()
        return await original(run_id, worker_nonce)

    monkeypatch.setattr(storage, 'mark_worker_interrupted', complete_first)
    response = await client.get('llm/runs/active')
    assert response.status_code == 200
    assert response.json() == {'active': False, 'run_id': None, 'status': None}
    assert (await storage.get_run_detail('llm_old'))['status'] == 'completed'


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
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, 'run_milestone_recovery_pass', AsyncMock(return_value=[]))
    proc = MagicMock(pid=1234)
    proc.wait.return_value = 0
    proc.poll.side_effect = [None, 0]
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
    assert launch.call_args.args[2] == storage._db._path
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
    if run_type == 'milestone':
        seed_holdout_oi(monkeypatch, tmp_path / 'holdout', '2026-03-10')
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
                'max_iterations': 25, 'direction': 'BOTH', 'backtest_mode': 'precise',
                'subprocess_pid': 1234}
    if run_type == 'milestone':
        expected['request_id'] = body['request_id']
    assert body == expected
    popen.assert_called_once()
    cmd = popen.call_args.args[0]
    assert cmd[cmd.index('--db-path') + 1] == storage._db._path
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


@pytest.mark.asyncio
async def test_unknown_probe_after_clean_completion_is_not_unresolved(monkeypatch):
    # JD-A-003: worker completes and removes its lease between snapshot and probe.
    from types import SimpleNamespace
    from backend.generator import run_recovery
    nonce = "c" * 32
    class Storage:
        _db = SimpleNamespace(_path="unused.db")
        async def get_recoverable_classic_runs(self):
            return [{"run_id": "llm_done", "status": "in_progress", "worker_nonce": nonce, "worker_handshake": 1}]
        async def get_run_detail(self, run_id):
            return {"run_id": run_id, "status": "completed", "worker_nonce": nonce}
        async def mark_worker_interrupted(self, *a):
            raise AssertionError("must not interrupt a completed run")
        async def clear_terminal_worker_lease(self, *a):
            return True
    monkeypatch.setattr(run_recovery, "probe_worker", lambda *a: "unknown")
    monkeypatch.setattr(run_recovery, "remove_dead_lease", lambda *a: True)
    assert await run_recovery.reconcile_classic(Storage()) == []


@pytest.mark.asyncio
async def test_unknown_probe_on_still_running_row_stays_unresolved(monkeypatch):
    from types import SimpleNamespace
    from backend.generator import run_recovery
    nonce = "d" * 32
    class Storage:
        _db = SimpleNamespace(_path="unused.db")
        async def get_recoverable_classic_runs(self):
            return [{"run_id": "llm_busy", "status": "in_progress", "worker_nonce": nonce, "worker_handshake": 1}]
        async def get_run_detail(self, run_id):
            return {"run_id": run_id, "status": "in_progress", "worker_nonce": nonce}
    monkeypatch.setattr(run_recovery, "probe_worker", lambda *a: "unknown")
    assert await run_recovery.reconcile_classic(Storage()) == [("llm_busy", "unknown")]
