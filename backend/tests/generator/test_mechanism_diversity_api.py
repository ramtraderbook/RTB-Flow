import pytest
from fastapi import FastAPI
import httpx
from backend.api import generator_routes as routes


@pytest.mark.asyncio
async def test_quality_endpoint_reports_all_proposals_without_writes(monkeypatch):
    class Storage:
        async def get_run_detail(self, run_id):
            return {'run_id': run_id}
        async def get_run_config_dict(self, run_id):
            return {'designer': {'features': {'quality_dashboard_v1': True}}}
        async def get_run_iterations(self, run_id):
            return [{'outcome': 'fail_validate', 'yaml_content': 'direction: LONG\nrequired_conditions:\n - indicator: delta_5m'}, {'outcome': 'fail_parse', 'yaml_content': '---'}]
        async def get_run_strategies(self, run_id):
            return []
    monkeypatch.setattr(routes, '_storage', Storage())
    report = await routes.llm_run_quality('r')
    assert report['mechanism_diversity']['yaml_count'] == 1
    assert report['mechanism_diversity']['unparseable_count'] == 1


@pytest.mark.asyncio
async def test_classic_capabilities_remain_enabled_by_persisted_flags(monkeypatch):
    class Storage:
        async def get_milestone(self, run_id): return None
        async def get_run_config_dict(self, run_id):
            return {'designer': {'features': {'quality_dashboard_v1': True, 'research_record_v1': True}}}
    monkeypatch.setattr(routes, '_get_storage', lambda: Storage())
    assert await routes.llm_run_capabilities('classic') == {
        'run_id': 'classic', 'milestone': False, 'quality_dashboard': True, 'research_record': True,
    }


@pytest.mark.asyncio
async def test_milestone_status_exposes_persisted_diversity_without_quality(monkeypatch):
    from backend.api import generator_routes as routes

    class Storage:
        async def get_milestone(self, run_id):
            return {'run_id': run_id, 'state': 'DESIGN'} if run_id == 'milestone' else None
        async def get_run_config_dict(self, run_id):
            return None
        async def get_run_iterations(self, run_id):
            return [
                {'id': 1, 'outcome': 'pass', 'yaml_content': 'direction: LONG\nrequired_conditions: []'},
                {'id': 2, 'outcome': 'fail_validate', 'yaml_content': 'direction: SHORT\nrequired_conditions: []'},
                {'id': 3, 'outcome': 'fail_parse', 'yaml_content': '---'},
            ]
        async def get_shortlist(self, run_id): return []
        async def get_validation_attempts(self, run_id): return []
        async def get_validated_candidate(self, run_id): return None

    monkeypatch.setattr(routes, '_get_storage', lambda: Storage())
    app = FastAPI()
    app.include_router(routes.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/api/generator/llm/milestones/milestone')
        assert response.status_code == 200
        diversity = response.json()['mechanism_diversity']
        assert diversity['yaml_count'] == 2
        assert diversity['unparseable_count'] == 1
        assert diversity['distinct_mechanisms'] == 2
        assert diversity['distinct_indicators'] == 0
        assert diversity['normalized_entropy'] == pytest.approx(1)
        assert diversity['dominant_share'] == pytest.approx(.5)
        assert (await client.get('/api/generator/llm/milestones/missing')).status_code == 404
