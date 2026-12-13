import pytest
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
