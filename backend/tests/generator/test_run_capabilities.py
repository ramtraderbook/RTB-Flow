"""GET /llm/runs/{id}/capabilities: lets the UI skip requests that would only 404."""
import json

import pytest


@pytest.mark.asyncio
async def test_capabilities_report_milestone_and_features_read_only(tmp_path, monkeypatch):
    import httpx
    from fastapi import FastAPI

    from backend.api import generator_routes as routes
    from backend.generator.models import LLMRunConfig
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database

    db = Database(str(tmp_path / 'caps.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        for run_id, features in [('on', {'quality_dashboard_v1': True, 'research_record_v1': True}),
                                 ('off', {}), ('legacy', None), ('corrupt', 'not-a-dict')]:
            await storage.save_llm_run(LLMRunConfig(run_id=run_id, strategy_brief='b', date_from='2026-01-01', date_to='2026-01-02',
                                                    indicator_filters={'modules': ['general']}))
            if features is not None:
                config = await storage.get_run_config_dict(run_id)
                config['designer'] = {'features': features}
                await db._conn.execute('UPDATE generator_runs SET config_json=? WHERE run_id=?', (json.dumps(config), run_id))
        await db._conn.execute("INSERT INTO generator_milestones(run_id, state, state_version, next_rank, created_at, updated_at)"
                               " VALUES ('off','COMPLETED',0,1,'x','x')")
        await db._conn.commit()
        before = db._conn.total_changes
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI(); app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            on = await client.get('/api/generator/llm/runs/on/capabilities')
            assert (on.status_code, on.json()) == (200, {'run_id': 'on', 'milestone': False,
                                                         'quality_dashboard': True, 'research_record': True})
            off = (await client.get('/api/generator/llm/runs/off/capabilities')).json()
            assert off == {'run_id': 'off', 'milestone': True, 'quality_dashboard': False, 'research_record': False}
            corrupt = (await client.get('/api/generator/llm/runs/corrupt/capabilities')).json()
            assert corrupt['quality_dashboard'] is False and corrupt['research_record'] is False
            legacy = (await client.get('/api/generator/llm/runs/legacy/capabilities')).json()
            assert legacy['quality_dashboard'] is False and legacy['milestone'] is False
            # generator_milestones has a FOREIGN KEY to generator_runs, so a milestone always has a run row.
            missing = await client.get('/api/generator/llm/runs/missing/capabilities')
            assert missing.status_code == 404
            # The gated endpoints keep their 404 contract when the flag is OFF.
            assert (await client.get('/api/generator/llm/runs/off/quality')).status_code == 404
        assert db._conn.total_changes == before
    finally:
        await db.close()
