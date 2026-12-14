import asyncio
import hashlib
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI

os.environ.setdefault('BINANCE_API_KEY', 'test')
os.environ.setdefault('BINANCE_API_SECRET', 'test')

from backend.api import generator_routes as routes
from backend.generator import request_assembler
from backend.generator.storage import GeneratorStorage
from backend.registry_bootstrap import build_backtest_registry
from backend.storage.database import Database
from backend.tests.generator.holdout_oi_test_helpers import seed_holdout_oi


@pytest.mark.asyncio
async def test_real_milestone_launch_failure_cannot_retry_as_classic_when_gate_stale(tmp_path, monkeypatch):
    seed_holdout_oi(monkeypatch, tmp_path, '2026-03-31')
    database = tmp_path / 'generator.db'
    db = Database(str(database))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        engine = SimpleNamespace(data_dir=str(tmp_path), _indicator_registry=build_backtest_registry()[0])
        passing = True
        patches = {'_engine': engine, '_storage': storage, '_current_run_id': None,
                   '_current_process': None, '_current_task': None, '_ws_manager': None,
                   '_llm_start_lock': asyncio.Lock(), '_milestone_coordinator': MagicMock(),
                   '_fidelity_gate_ready': lambda: passing,
                   '_get_nautilus_venv_python': lambda: 'python',
                   '_ensure_nautilus_cache_coverage_or_400': lambda *args, **kwargs: None,
                   '_feed_exclusions': lambda *args: {}, '_resolve_llm_logs_root': lambda: str(tmp_path),
                   'wait_for_generator_worker': AsyncMock(return_value=0)}
        for name, value in patches.items():
            monkeypatch.setattr(routes, name, value)
        seen = []
        original = request_assembler.assemble_strategy_request

        def observe(**kwargs):
            result = original(**kwargs)
            seen.append((kwargs['run_id'], result))
            return result

        monkeypatch.setattr(request_assembler, 'assemble_strategy_request', observe)
        process = MagicMock(pid=32111)
        spawn = MagicMock(side_effect=[OSError('synthetic spawn failure'), process])
        monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
        app = FastAPI()
        app.include_router(routes.router)
        body = {'strategy_brief': 'Test continuation from order flow',
                'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31',
                               'indicator_filters': {'modules': ['orderflow']}},
                'designer': {'target_passed': 2}}

        def file_hashes():
            return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in (database, tmp_path / 'generator.db-wal') if p.exists()}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            first = await client.post('/api/generator/llm/milestones', json=body)
            assert first.status_code == 500, first.text
            [(run_id, request)] = seen
            assert await storage.get_milestone(run_id) is not None
            assert (await storage.get_llm_run_config(run_id)).status == 'error'
            hashes_before = file_hashes()
            passing = False
            engine._indicator_registry = build_backtest_registry()[0]
            response = await client.post('/api/generator/llm/runs', json={**body, 'strategy_request': request.model_dump(mode='json')})
            assert response.status_code == 400, response.text
            assert response.json() == {'detail': routes._FIDELITY_NOT_READY}
            assert file_hashes() == hashes_before
            spawn.assert_called_once()
    finally:
        await db.close()
