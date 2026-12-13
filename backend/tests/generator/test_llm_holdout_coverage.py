"""Milestone holdout OI admission uses the Replay data root."""
from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import generator_routes as routes
from backend_nautilus.api import backtest_routes


def test_missing_preroll_aggtrades_blocks_admission(tmp_path, monkeypatch):
    monkeypatch.setattr(backtest_routes, '_DATA_DIR', tmp_path)
    oi = tmp_path / 'btcusdt' / 'oi_history'
    oi.mkdir(parents=True)
    for i in range(21):
        (oi / f'{(date(2026, 3, 11) + timedelta(days=i)).isoformat()}.parquet').touch()
    folder = tmp_path / 'btcusdt' / 'aggTrades'
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(1, 21):
        (folder / f'{(date(2026, 3, 11) + timedelta(days=i)).isoformat()}.parquet').touch()
    error = routes._holdout_oi_error({'date_from': '2026-03-25', 'date_to': '2026-03-31'})
    assert error and 'aggTrades' in error and '2026-03-11' in error


@pytest.mark.parametrize('missing', [1, 7, 0])
def test_preflight_holdout_oi_coverage(tmp_path, monkeypatch, missing):
    monkeypatch.setattr(backtest_routes, '_DATA_DIR', tmp_path)
    folder = tmp_path / 'btcusdt' / 'oi_history'
    folder.mkdir(parents=True)
    days = [(date(2026, 3, 11) + timedelta(days=i)).isoformat() for i in range(21)]
    for day in days[missing:]:
        (folder / f'{day}.parquet').touch()
    trades = tmp_path / 'btcusdt' / 'aggTrades'
    trades.mkdir(parents=True)
    for day in days:
        (trades / f'{day}.parquet').touch()
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31'}}
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_preflight_prompt_tokens', return_value=100), \
         patch.object(routes, '_preflight_launch_checks', return_value={'milestone_configured': True, 'engine_available': True, 'run_in_progress': None, 'config_errors': []}), \
         patch('backend.llm.factory.list_available_providers', return_value=[{'provider': 'opencode_zen', 'configured': True}]), \
         TestClient(app) as client:
        response = client.post('/api/generator/llm/preflight', json=body)
    assert response.status_code == 200
    result = response.json()
    errors = result['launch']['config_errors']
    assert bool(errors) == bool(missing)
    for day in days[:missing]:
        assert day in errors[0]
    if missing:
        assert not result['ready']


@pytest.mark.parametrize('files_in_repo', [False, True])
def test_relative_root_uses_replay_cwd_for_preflight_and_admission(tmp_path, monkeypatch, files_in_repo):
    from pathlib import Path

    lab = tmp_path / 'lab'
    repo = tmp_path / 'repo'
    lab.mkdir()
    repo.mkdir()
    monkeypatch.chdir(lab)
    monkeypatch.setattr(backtest_routes, '_PROJECT_ROOT', repo)
    monkeypatch.setattr(backtest_routes, '_DATA_DIR', Path('relative-data'))
    folder = (repo if files_in_repo else lab) / 'relative-data' / 'btcusdt' / 'oi_history'
    folder.mkdir(parents=True)
    days = [(date(2026, 3, 11) + timedelta(days=i)).isoformat() for i in range(21)]
    trades = folder.parent / 'aggTrades'
    trades.mkdir(parents=True)
    for day in days:
        (folder / f'{day}.parquet').touch()
        (trades / f'{day}.parquet').touch()
    storage = MagicMock()
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    storage.get_running_batch_run = AsyncMock(return_value=None)
    storage.admit_screening_milestone = AsyncMock()
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', MagicMock(data_dir=str(tmp_path)))
    monkeypatch.setattr(routes, '_milestone_coordinator', MagicMock())
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_current_task', None)
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31'}}
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_preflight_prompt_tokens', return_value=100), \
         patch.object(routes, '_preflight_launch_checks', return_value={'milestone_configured': True, 'engine_available': True, 'run_in_progress': None, 'config_errors': []}), \
         patch('backend.llm.factory.list_available_providers', return_value=[{'provider': 'opencode_zen', 'configured': True}]), \
         patch.object(routes.subprocess, 'Popen') as spawn, TestClient(app) as client:
        preflight = client.post('/api/generator/llm/preflight', json=body)
        assert preflight.status_code == 200
        errors = preflight.json()['launch']['config_errors']
        expected = 'Faltan archivos OI del precalentamiento o holdout para Replay: ' + ', '.join(days)
        assert errors == ([] if files_in_repo else [expected])
        if not files_in_repo:
            response = client.post('/api/generator/llm/milestones', json=body)
            assert response.status_code == 400
            assert response.json()['detail'] == expected
            storage.admit_screening_milestone.assert_not_awaited()
            spawn.assert_not_called()


def test_admission_rechecks_after_preflight(tmp_path, monkeypatch):
    monkeypatch.setattr(backtest_routes, '_DATA_DIR', tmp_path)
    folder = tmp_path / 'btcusdt' / 'oi_history'
    folder.mkdir(parents=True)
    days = [(date(2026, 3, 11) + timedelta(days=i)).isoformat() for i in range(21)]
    trades = folder.parent / 'aggTrades'
    trades.mkdir(parents=True)
    for day in days:
        (folder / f'{day}.parquet').touch()
        (trades / f'{day}.parquet').touch()
    storage = MagicMock()
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    storage.get_running_batch_run = AsyncMock(return_value=None)
    storage.admit_screening_milestone = AsyncMock()
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', MagicMock(data_dir=str(tmp_path)))
    monkeypatch.setattr(routes, '_milestone_coordinator', MagicMock())
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_current_task', None)
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31'}}
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_preflight_prompt_tokens', return_value=100), \
         patch.object(routes, '_preflight_launch_checks', return_value={'milestone_configured': True, 'engine_available': True, 'run_in_progress': None, 'config_errors': []}), \
         patch('backend.llm.factory.list_available_providers', return_value=[{'provider': 'opencode_zen', 'configured': True}]), \
         patch.object(routes.subprocess, 'Popen') as spawn, TestClient(app) as client:
        assert not client.post('/api/generator/llm/preflight', json=body).json()['launch']['config_errors']
        # Simulate one externally deleted filename without deleting a fixture.
        from pathlib import Path
        original_is_file = Path.is_file
        missing_path = folder / f'{days[0]}.parquet'
        monkeypatch.setattr(Path, 'is_file', lambda path: False if path == missing_path else original_is_file(path))
        response = client.post('/api/generator/llm/milestones', json=body)
    assert response.status_code == 400
    assert response.json()['detail'] == f'Faltan archivos OI del precalentamiento o holdout para Replay: {days[0]}'
    storage.admit_screening_milestone.assert_not_awaited()
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_complete_window_admission_persists_and_spawns(tmp_path, monkeypatch):
    import asyncio
    import httpx
    from backend.tests.generator.holdout_oi_test_helpers import seed_holdout_oi

    seed_holdout_oi(monkeypatch, tmp_path, '2026-03-31')
    storage = MagicMock()
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    storage.get_running_batch_run = AsyncMock(return_value=None)
    storage.admit_screening_milestone = AsyncMock(side_effect=lambda run, intent, runtime: (run.run_id, intent.request_id, True))
    storage.record_worker_launch = AsyncMock()
    storage._db._path = str(tmp_path / 'unused.db')
    process = MagicMock(pid=1234)
    process.poll.return_value = None
    spawn = MagicMock(return_value=process)
    for key, value in {'_storage': storage, '_engine': MagicMock(data_dir=str(tmp_path)),
                       '_ws_manager': None, '_current_run_id': None, '_current_process': None,
                       '_current_task': None, '_llm_start_lock': asyncio.Lock(),
                       '_milestone_coordinator': MagicMock()}.items():
        monkeypatch.setattr(routes, key, value)
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, '_populate_runtime_catalog', lambda *args, **kwargs: {})
    monkeypatch.setattr(routes, '_resolve_llm_logs_root', lambda: str(tmp_path))
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    async def watcher(*args):
        await asyncio.Event().wait()
    monkeypatch.setattr(routes, 'wait_for_generator_worker', watcher)
    app = FastAPI()
    app.include_router(routes.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/api/generator/llm/milestones', json={
            'strategy_brief': 'scalping',
            'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31'},
        })
    if routes._current_task is not None:
        routes._current_task.cancel()
        await asyncio.gather(routes._current_task, return_exceptions=True)
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'started'
    storage.admit_screening_milestone.assert_awaited_once()
    assert storage.admit_screening_milestone.await_args.args[0].run_id == response.json()['run_id']
    spawn.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['classic', 'staged_missing', 'launched_missing', 'legacy_staged'])
async def test_retry_holdout_boundaries(tmp_path, monkeypatch, case):
    import asyncio
    import httpx
    from backend.tests.generator.strategy_intent_test_helpers import request_payload

    monkeypatch.setattr(backtest_routes, '_DATA_DIR', tmp_path)
    storage = MagicMock()
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    storage.get_running_batch_run = AsyncMock(return_value=None)
    storage.find_idempotent_request = AsyncMock(return_value=('reserved', 'request'))
    holdout = {'date_from': '2026-03-25', 'date_to': '2026-03-31'}
    existing = MagicMock(status='in_progress' if case == 'launched_missing' else 'staged',
                         catalog_snapshot={}, holdout_window=holdout if case in ('staged_missing', 'launched_missing') else None)
    storage.get_llm_run_config = AsyncMock(return_value=existing)
    storage.admit_request_aware_llm_run = AsyncMock(return_value=('reserved', 'request', False))
    storage.save_llm_run = AsyncMock()
    storage.merge_run_config_json = AsyncMock()
    storage.prepare_request_run_retry = AsyncMock(return_value=True)
    storage.record_worker_launch = AsyncMock()
    storage._db._path = str(tmp_path / 'unused.db')
    process = MagicMock(pid=1234)
    process.poll.return_value = None
    spawn = MagicMock(return_value=process)
    for key, value in {'_storage': storage, '_engine': MagicMock(data_dir=str(tmp_path)),
                       '_ws_manager': None, '_current_run_id': None, '_current_process': None,
                       '_current_task': None, '_llm_start_lock': asyncio.Lock(),
                       '_milestone_coordinator': MagicMock()}.items():
        monkeypatch.setattr(routes, key, value)
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, '_populate_runtime_catalog', lambda *args, **kwargs: {})
    monkeypatch.setattr(routes, '_resolve_llm_logs_root', lambda: str(tmp_path))
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    async def watcher(*args):
        await asyncio.Event().wait()
    monkeypatch.setattr(routes, 'wait_for_generator_worker', watcher)
    app = FastAPI()
    app.include_router(routes.router)
    payload = {'strategy_brief': 'scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31'}} if case == 'classic' else {'strategy_request': request_payload(mode='staged', ambiguities=[])}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/api/generator/llm/runs', json=payload)
    if routes._current_task is not None:
        routes._current_task.cancel()
        await asyncio.gather(routes._current_task, return_exceptions=True)
    if case == 'staged_missing':
        assert response.status_code == 400, response.text
        assert response.json()['detail'] == 'Faltan archivos OI del precalentamiento o holdout para Replay: ' + ', '.join(f'2026-03-{day:02d}' for day in range(11, 32))
        storage.prepare_request_run_retry.assert_not_awaited()
        storage.merge_run_config_json.assert_not_awaited()
        storage.record_worker_launch.assert_not_awaited()
        spawn.assert_not_called()
    elif case == 'launched_missing':
        assert response.status_code == 200, response.text
        assert response.json()['idempotent_replay'] is True
        assert response.json()['status'] == 'in_progress'
        storage.prepare_request_run_retry.assert_not_awaited()
        spawn.assert_not_called()
    else:
        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'started'
        spawn.assert_called_once()
