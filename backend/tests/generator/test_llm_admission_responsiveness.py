"""Admission coverage must not block unrelated ASGI requests."""
import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from backend.api import generator_routes as routes
from backend.tests.generator.strategy_intent_test_helpers import request_payload


@pytest.mark.asyncio
@pytest.mark.parametrize('lane', ['classic', 'milestone', 'milestone_relative', 'staged'])
@pytest.mark.parametrize('fails', [False, True])
@pytest.mark.parametrize('cancel', [False, True])
async def test_slow_coverage_keeps_health_responsive_and_guards_admission(monkeypatch, tmp_path, lane, fails, cancel):
    entered, release = threading.Event(), threading.Event()
    def coverage(*args, **kwargs):
        entered.set()
        release.wait(1)
        if fails:
            raise HTTPException(400, detail={'error': 'NAUTILUS_CACHE_COVERAGE_INCOMPLETE'})

    storage = MagicMock()
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    storage.get_running_batch_run = AsyncMock(return_value=None)
    storage.get_milestone = AsyncMock(return_value=None)
    storage.find_idempotent_request = AsyncMock(return_value=('reserved', 'request') if lane == 'staged' else None)
    existing = MagicMock(status='staged', catalog_snapshot={}, holdout_window=None)
    storage.get_llm_run_config = AsyncMock(return_value=existing)
    storage.admit_request_aware_llm_run = AsyncMock(return_value=('reserved', 'request', False))
    storage.admit_screening_milestone = AsyncMock(side_effect=lambda run, intent, runtime: (run.run_id, intent.request_id, True))
    storage.save_llm_run = AsyncMock()
    storage.merge_run_config_json = AsyncMock()
    storage.prepare_request_run_retry = AsyncMock(return_value=True)
    storage.record_worker_launch = AsyncMock()
    storage._db._path = str(tmp_path / 'unused.db')
    from backend_nautilus.api import backtest_routes
    if lane == 'milestone_relative':
        from pathlib import Path
        repo, lab = tmp_path / 'repo', tmp_path / 'lab'
        repo.mkdir()
        lab.mkdir()
        monkeypatch.chdir(lab)
        monkeypatch.setattr(backtest_routes, '_PROJECT_ROOT', repo)
        monkeypatch.setattr(backtest_routes, '_DATA_DIR', Path('relative-data'))
        oi = repo / 'relative-data' / 'btcusdt' / 'oi_history'
    else:
        monkeypatch.setattr(backtest_routes, '_DATA_DIR', tmp_path)
        oi = tmp_path / 'btcusdt' / 'oi_history'
    from backend.tests.generator.holdout_oi_test_helpers import seed_holdout_oi
    seed_holdout_oi(monkeypatch, oi.parent.parent, '2026-03-31')
    if lane == 'milestone_relative':
        monkeypatch.setattr(backtest_routes, '_DATA_DIR', Path('relative-data'))
    loop_thread = threading.get_ident()
    feed_exclusions = routes._feed_exclusions
    def assert_feed_off_loop(*args, **kwargs):
        assert threading.get_ident() != loop_thread, 'feed scan blocked the event loop'
        return feed_exclusions(*args, **kwargs)
    monkeypatch.setattr(routes, '_feed_exclusions', assert_feed_off_loop)
    engine = MagicMock(data_dir=str(tmp_path))
    process = MagicMock(pid=1234)
    process.poll.return_value = None
    spawn = MagicMock(return_value=process)
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', engine)
    monkeypatch.setattr(routes, '_ws_manager', None)
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_current_task', None)
    monkeypatch.setattr(routes, '_llm_start_lock', asyncio.Lock())
    monkeypatch.setattr(routes, '_milestone_coordinator', MagicMock())
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', coverage)
    monkeypatch.setattr(routes, '_populate_runtime_catalog', lambda *args, **kwargs: {})
    monkeypatch.setattr(routes, '_resolve_llm_logs_root', lambda: str(tmp_path))
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    async def watcher(*args):
        await asyncio.Event().wait()
    monkeypatch.setattr(routes, 'wait_for_generator_worker', watcher)
    app = FastAPI()
    app.include_router(routes.router)
    @app.get('/health')
    async def health():
        return {'ok': True}
    payload = {'strategy_brief': 'Order-flow scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31'}}
    if lane == 'staged':
        payload = {'strategy_request': request_payload(mode='staged', ambiguities=[])}
    url = '/api/generator/llm/milestones' if lane in ('milestone', 'milestone_relative') else '/api/generator/llm/runs'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        first = asyncio.create_task(client.post(url, json=payload))
        await asyncio.sleep(.05)
        assert entered.is_set()
        health_response = await client.get('/health')
        responsive = not first.done()
        second = asyncio.create_task(client.post('/api/generator/llm/runs', json={
            'strategy_brief': 'Another scalping strategy',
            'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31'},
        }))
        await asyncio.sleep(.02)
        waiting = not second.done()
        if cancel:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            storage.save_llm_run.assert_not_awaited()
            storage.prepare_request_run_retry.assert_not_awaited()
            spawn.assert_not_called()
        release.set()
        response = None if cancel else await first
        second_response = await second
    if routes._current_task is not None:
        routes._current_task.cancel()
        await asyncio.gather(routes._current_task, return_exceptions=True)
    assert health_response.json() == {'ok': True}
    assert responsive, 'coverage blocked the event loop'
    assert waiting, 'concurrent admission bypassed the lock'
    expected_second = 400 if fails else (200 if cancel else 409)
    assert second_response.status_code == expected_second, second_response.text
    if fails:
        if not cancel:
            assert response.status_code == 400, response.text
            assert response.json() == {'detail': {'error': 'NAUTILUS_CACHE_COVERAGE_INCOMPLETE'}}
        storage.admit_screening_milestone.assert_not_awaited()
        storage.save_llm_run.assert_not_awaited()
        storage.prepare_request_run_retry.assert_not_awaited()
        spawn.assert_not_called()
    else:
        started = second_response if cancel else response
        assert started.status_code == 200, started.text
        assert started.json()['status'] == 'started'
        spawn.assert_called_once()
        if lane == 'milestone_relative' and not cancel:
            storage.admit_screening_milestone.assert_awaited_once()
            saved = storage.admit_screening_milestone.await_args.args[0]
            assert saved.run_id == started.json()['run_id']
            assert saved.design_window == {'date_from': '2026-03-01', 'date_to': '2026-03-24'}
            assert saved.holdout_window == {'date_from': '2026-03-25', 'date_to': '2026-03-31'}
