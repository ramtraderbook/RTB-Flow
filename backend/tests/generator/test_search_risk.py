import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.generator.search_risk import build_search_risk
import backend.api.generator_routes as routes


def test_summary_uses_owning_attempts_and_warns_about_small_samples():
    row = {'id': 7, 'run_id': 'r', 'iteration_number': 2, 'total_trades': 4,
           'fitness_json': json.dumps({'replay_approval': {'verdict': 'APPROVED', 'source': 'fresh_replay', 'date_from': '2026-01-01', 'date_to': '2026-01-10', 'nautilus_run_id': 'fresh'}})}
    iterations = [{'iteration': 1, 'outcome': 'fail_validate'}, {'iteration': 2, 'outcome': 'pass'}, {'iteration': 3, 'outcome': 'pass'}]
    result = build_search_risk(row, {'date_from': '2026-01-01', 'date_to': '2026-01-10'}, iterations, 3, 'missing')
    assert result['attempts']['iterations'] == 2
    assert result['attempts']['candidates'] == 3
    assert result['attempts']['rejections']['validation'] == 1
    assert result['robustness'] == {'fase_c': 'missing', 'wfo_oos': 'missing', 'dsr': 'missing', 'pbo': 'missing'}
    assert result['sample_warnings'] == ['low_trades', 'short_window']
    assert result['replay_approval'] == 'approved'


def test_missing_evidence_never_approves():
    result = build_search_risk({'id': 1}, {}, [], None, 'rejected')
    assert result['replay_approval'] == 'missing'
    assert result['robustness']['fase_c'] == 'rejected'
    assert 'trades_unknown' in result['sample_warnings']
    assert 'window_unknown' in result['sample_warnings']


def test_route_returns_404_and_summary_without_writes():
    storage = MagicMock()
    storage.get_strategy_by_id = AsyncMock(side_effect=[None, {'id': 7, 'run_id': 'r', 'strategy_name': 'probe', 'yaml_content': 'name: probe', 'fitness_json': '{}'}])
    storage.get_run_detail = AsyncMock(return_value={'strategies': []})
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.get_run_iterations = AsyncMock(return_value=[])
    routes.set_generator_components(MagicMock(), storage, ws_manager=None)
    app = FastAPI(); app.include_router(routes.router)
    with patch('backend_nautilus.live.robustness_gate.check_robustness_receipt') as checker, TestClient(app) as client:
        assert client.get('/api/generator/strategies/999/search-risk').status_code == 404
        response = client.get('/api/generator/strategies/7/search-risk')
        assert response.status_code == 200
        assert response.json()['robustness']['fase_c'] == 'validated'
        checker.assert_called_once()
    assert not storage.record_strategy_promotion.called


@pytest.mark.asyncio
async def test_real_sqlite_api_is_read_only_and_respects_candidate_boundary(tmp_path):
    import httpx
    from backend.storage.database import Database
    from backend.generator.storage import GeneratorStorage
    db = Database(str(tmp_path / 'risk.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        conn = db._conn
        await conn.execute("INSERT INTO generator_runs (run_id,status,mode,config_json,created_at) VALUES ('r','completed','llm',?, 'now')", (json.dumps({'date_from': '2026-01-01', 'date_to': '2026-01-10'}),))
        cursor = await conn.execute("INSERT INTO generator_strategies (run_id,strategy_name,direction,yaml_content,passes_filters,created_at,iteration_number,total_trades) VALUES ('r','probe','LONG','name: probe',1,'now',2,4)")
        strategy_id = cursor.lastrowid
        for number, outcome in [(1, 'fail_validate'), (2, 'pass'), (3, 'fail_fitness')]:
            await conn.execute("INSERT INTO llm_iterations (run_id,iteration,strategy_name,created_at,outcome) VALUES ('r',?,'probe','now',?)", (number, outcome))
        await conn.commit()
        before = conn.total_changes
        routes.set_generator_components(MagicMock(), storage, ws_manager=None)
        app = FastAPI(); app.include_router(routes.router)
        with patch('backend_nautilus.live.robustness_gate.check_robustness_receipt'):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.get(f'/api/generator/strategies/{strategy_id}/search-risk')
        assert response.status_code == 200
        body = response.json()
        assert body['attempts']['iterations'] == 2
        assert body['attempts']['candidates'] == 1
        assert body['attempts']['rejections']['validation'] == 1
        assert body['attempts']['rejections']['screening'] == 0
        assert conn.total_changes == before
    finally:
        await db.close()


@pytest.mark.parametrize('present,bound,expected', [(False, (), 'missing'), (True, (), 'stale_or_unbound'), (True, ('REJECT',), 'rejected')])
def test_receipt_failure_states(tmp_path, present, bound, expected):
    from backend_nautilus.live.robustness_gate import RobustnessReceiptRejected
    if present:
        folder = tmp_path / 'scenarios_probe_1'
        folder.mkdir()
        (folder / 'scenarios.json').write_text('{}')
    failure = RobustnessReceiptRejected('rejected', strategy='probe', lane='production-save', best_verdict=None, bound_fresh_verdicts=bound, max_age_days=30, rerun_cmd='')
    storage = MagicMock()
    storage.get_strategy_by_id = AsyncMock(return_value={'id': 7, 'run_id': 'r', 'strategy_name': 'probe', 'yaml_content': 'name: probe'})
    storage.get_run_detail = AsyncMock(return_value={'strategies': []})
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.get_run_iterations = AsyncMock(return_value=[])
    routes.set_generator_components(MagicMock(), storage, ws_manager=None)
    app = FastAPI(); app.include_router(routes.router)
    with patch.object(routes, '_RESULTS_DIR', tmp_path), patch('backend_nautilus.live.robustness_gate.check_robustness_receipt', side_effect=failure), TestClient(app) as client:
        response = client.get('/api/generator/strategies/7/search-risk')
    assert response.status_code == 200
    assert response.json()['robustness']['fase_c'] == expected
