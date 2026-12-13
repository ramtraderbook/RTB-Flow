import httpx
import pytest
from fastapi import FastAPI

from backend.api import generator_routes as routes
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest.mark.asyncio
async def test_rejected_directions_and_historical_projection(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'test.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = LLMRunConfig(run_id='run', strategy_brief='scalp', date_from='2026-01-01', date_to='2026-01-02', indicator_filters={'modules': ['general']})
        await storage.save_llm_run(run)
        ids = []
        for number, content in enumerate(('direction: SHORT\n', 'direction: SHORT\n', 'direction: SHORT\n', 'direction: [', '', 'direction: LONG\n', 'direction: [SHORT]\n'), 1):
            strategy_id = await storage.save_llm_iteration('run', number, content, content, {'outcome': 'fail_validate'}, {})
            ids.append(strategy_id)
            await storage.save_rejected_strategy('run', number, 'rejected', content, 'novelty' if number == 1 else 'fire_rate', 'rejected', 'fail_validate')
        # Independently reproduce a historical bogus LONG, not relying on the new insert.
        await db._conn.execute('UPDATE generator_strategies SET direction=? WHERE id=?', ('LONG', ids[2]))
        await db._conn.commit()
        before = db._conn.total_changes
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI()
        app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/api/generator/llm/runs/run/iterations')
            detail = await client.get(f'/api/generator/strategies/{ids[2]}')
        assert response.status_code == 200
        assert [row['direction'] for row in response.json()] == ['SHORT', 'SHORT', 'SHORT', None, None, 'LONG', None]
        assert detail.status_code == 200
        assert detail.json()['direction'] == 'SHORT'
        assert db._conn.total_changes == before
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_failed_backtest_direction_provisional_terminal_and_legacy(tmp_path):
    db = Database(str(tmp_path / 'test.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(run_id='run', strategy_brief='scalp', date_from='2026-01-01', date_to='2026-01-02', indicator_filters={'modules': ['general']}))
        await storage.upsert_llm_iteration_early('run', 1, 'backtesting', yaml_content='direction: SHORT\n')
        provisional = await storage.get_run_iterations('run')
        assert provisional[0]['outcome'] == 'backtesting'
        assert provisional[0]['direction'] is None
        short_id = await storage.save_llm_iteration('run', 1, '', 'direction: SHORT\n', {'outcome': 'fail_backtest'}, {})
        unknown_id = await storage.save_llm_iteration('run', 2, '', 'direction: [', {'outcome': 'fail_backtest'}, {})
        await storage.update_run_stats('run', best_fitness=0, passed_count=0, failed_count=2)
        rows = await storage.get_run_iterations('run')
        assert [(r['outcome'], r['direction']) for r in rows] == [('fail_backtest', 'SHORT'), ('fail_backtest', None)]
        assert (await storage.get_strategy_detail(short_id))['direction'] == 'SHORT'
        assert (await storage.get_strategy_detail(unknown_id))['direction'] is None
        run = await storage.get_run_detail('run')
        assert (run['total_tested'], run['passed_count'], run['failed_count']) == (2, 0, 2)
        # Reproduce historical fabricated values; reads must never rewrite them.
        await db._conn.execute('UPDATE generator_strategies SET direction=? WHERE id IN (?, ?)', ('LONG', short_id, unknown_id))
        await db._conn.commit()
        before = db._conn.total_changes
        assert [r['direction'] for r in await storage.get_run_iterations('run')] == ['SHORT', None]
        assert (await storage.get_strategy_detail(short_id))['direction'] == 'SHORT'
        assert (await storage.get_strategy_detail(unknown_id))['direction'] is None
        assert db._conn.total_changes == before
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_successful_iteration_preserves_explicit_direction(tmp_path):
    db = Database(str(tmp_path / 'test.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(run_id='run', strategy_brief='scalp', date_from='2026-01-01', date_to='2026-01-02', indicator_filters={'modules': ['general']}))
        strategy_id = await storage.save_llm_iteration('run', 1, 'direction: SHORT\n', 'direction: SHORT\n', {'outcome': 'success'}, {'direction': 'LONG', 'passes_filters': True})
        assert (await storage.get_strategy_detail(strategy_id))['direction'] == 'LONG'
        assert (await storage.get_run_iterations('run'))[0]['direction'] == 'LONG'
        fallback_id = await storage.save_llm_iteration('run', 2, 'direction: SHORT\n', 'direction: SHORT\n', {'outcome': 'success'}, {})
        assert (await storage.get_strategy_detail(fallback_id))['direction'] == 'LONG'
        assert (await storage.get_run_iterations('run'))[1]['direction'] == 'LONG'
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_independently_seeded_legacy_reject_detail(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'test.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(run_id='old', strategy_brief='scalp', date_from='2026-01-01', date_to='2026-01-02', indicator_filters={'modules': ['general']}))
        await db._conn.execute("INSERT INTO generator_strategies (run_id, strategy_name, direction, yaml_content, passes_filters, created_at, iteration_number) VALUES ('old', 'legacy', 'LONG', 'direction: SHORT', 0, 'old', 1)")
        await db._conn.execute("INSERT INTO llm_iterations (run_id, iteration, strategy_name, yaml_content, passes_filters, created_at, outcome, rejection_layer) VALUES ('old', 1, 'legacy', 'direction: SHORT', 0, 'old', 'fail_validate', 'fire_rate')")
        await db._conn.commit()
        before = db._conn.total_changes
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI()
        app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            iterations = await client.get('/api/generator/llm/runs/old/iterations')
            detail = await client.get('/api/generator/strategies/1')
        assert iterations.status_code == detail.status_code == 200
        assert iterations.json()[0]['direction'] == detail.json()['direction'] == 'SHORT'
        assert db._conn.total_changes == before
    finally:
        await db.close()
