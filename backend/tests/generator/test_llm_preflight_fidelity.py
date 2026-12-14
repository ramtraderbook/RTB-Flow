"""Fidelity readiness remains a launch gate and can be requested independently."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import generator_routes as routes
from backend.tests.generator.test_llm_launch_preflight import BODY


@pytest.mark.parametrize('state,expected', [
    ('needed', 'missing_or_stale'), ('running', 'refreshing'),
    ('failed', 'failed'), ('ready', 'ready'), ('interrupted', 'failed'),
])
def test_preflight_reports_fidelity_without_changing_gate(state, expected):
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_milestone_coordinator', MagicMock()), \
         patch.object(routes, '_get_nautilus_venv_python', return_value='python'), \
         patch.object(routes, '_fidelity_gate_ready', return_value=state == 'ready'), \
         patch('backend.generator.fidelity_refresh.request_status', return_value={'status': state}), \
         patch('backend.llm.factory.list_available_providers', return_value=[]), TestClient(app) as client:
        result = client.post('/api/generator/llm/preflight?lane=classic', json=BODY).json()
    assert result['fidelity']['status'] == expected
    assert isinstance(result['fidelity']['message_es'], str)
    assert (routes._FIDELITY_NOT_READY in result['launch']['config_errors']) == (state != 'ready')
    if state != 'ready':
        assert result['ready'] is False


def test_existing_stale_summary_binds_for_recovery(tmp_path, monkeypatch):
    summary = tmp_path / 'summary.json'
    summary.write_text('{"gate_status":"untested"}')
    monkeypatch.setenv('RTB_FIDELITY_GATES_SUMMARY', str(summary))
    coordinator = MagicMock()
    with patch.object(routes, '_storage', MagicMock()), patch.object(routes, '_milestone_coordinator', None), \
         patch.object(routes, '_current_run_id', None), patch.object(routes, '_fidelity_gate_ready', return_value=False), \
         patch('backend.generator.milestone_runtime.build_productive_coordinator', return_value=coordinator):
        assert routes._ensure_milestone_coordinator()
        assert routes._milestone_coordinator is coordinator


@pytest.mark.parametrize('lane', ['classic', 'milestone'])
def test_first_passing_evidence_binds_without_restart(tmp_path, monkeypatch, lane):
    summary = tmp_path / 'fidelity.json'
    monkeypatch.setenv('RTB_FIDELITY_GATES_SUMMARY', str(summary))
    payload = {**BODY, 'run_config': {**BODY['run_config'], 'date_from': '2026-09-02', 'date_to': '2026-10-12'}}
    app = FastAPI()
    app.include_router(routes.router)
    def build(storage, root, **kwargs):
        if not summary.exists():
            raise RuntimeError('missing')
        return MagicMock()
    with patch('backend.generator.milestone_runtime.build_productive_coordinator', side_effect=build) as builder, \
         patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_get_nautilus_venv_python', return_value='python'), \
         patch.object(routes, '_holdout_oi_error', return_value=None), \
         patch.object(routes, '_fidelity_gate_ready', side_effect=lambda: summary.exists()), \
         patch('backend.generator.fidelity_refresh.request_status', return_value={'status': 'needed'}), \
         patch('backend.llm.factory.list_available_providers', return_value=[{'provider': 'opencode_zen', 'configured': True}]), TestClient(app) as client:
        routes.set_generator_components(MagicMock(), MagicMock(), None)
        before = client.post(f'/api/generator/llm/preflight?lane={lane}', json=payload).json()
        assert before['ready'] is False and before['launch']['milestone_configured'] is False
        summary.write_text('{"gate_status":"passed"}')
        after = client.post(f'/api/generator/llm/preflight?lane={lane}', json=payload).json()
        assert after['ready'] is True and after['launch']['milestone_configured'] is True
        assert builder.call_count <= 2
        routes.clear_generator_components()


def test_concurrent_first_preflights_bind_once_and_unpassed_never_binds(tmp_path, monkeypatch):
    summary = tmp_path / 'summary.json'
    monkeypatch.setenv('RTB_FIDELITY_GATES_SUMMARY', str(summary))
    body = routes.LLMRunBody(**BODY)
    with patch.object(routes, '_storage', MagicMock()), patch.object(routes, '_milestone_coordinator', None), \
         patch.object(routes, '_current_run_id', None), \
         patch.object(routes, '_get_nautilus_venv_python', return_value='python'), \
         patch.object(routes, '_fidelity_gate_ready', side_effect=lambda: summary.exists()), \
         patch('backend.generator.milestone_runtime.build_productive_coordinator', return_value=MagicMock()) as builder:
        assert routes._preflight_launch_checks(body)['milestone_configured'] is False
        builder.assert_not_called()
        summary.write_text('{"gate_status":"passed"}')
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: routes._preflight_launch_checks(body), range(8)))
        assert all(result['milestone_configured'] for result in results)
        builder.assert_called_once()


def test_no_binding_during_run_or_when_evidence_failed():
    body = routes.LLMRunBody(**BODY)
    with patch.object(routes, '_storage', MagicMock()), patch.object(routes, '_milestone_coordinator', None), \
         patch.object(routes, '_get_nautilus_venv_python', return_value='python'), \
         patch('backend.generator.milestone_runtime.build_productive_coordinator') as builder:
        with patch.object(routes, '_current_run_id', 'active'), patch.object(routes, '_fidelity_gate_ready', return_value=True):
            assert routes._preflight_launch_checks(body)['milestone_configured'] is False
        with patch.object(routes, '_current_run_id', None), patch.object(routes, '_fidelity_gate_ready', return_value=False):
            assert routes._preflight_launch_checks(body)['milestone_configured'] is False
        builder.assert_not_called()


def test_first_binding_serializes_with_milestone_launch():
    entered, release = threading.Event(), threading.Event()
    coordinator = MagicMock()
    def build(*args, **kwargs):
        assert routes._llm_start_lock.locked()
        entered.set()
        assert release.wait(5)
        return coordinator
    def preflight(*args):
        return routes._ensure_milestone_coordinator()
    async def launch(*args, **kwargs):
        assert routes._milestone_coordinator is coordinator
        return {'started': True}
    async def race():
        pre = asyncio.create_task(routes._llm_launch_preflight_route(routes.LLMRunBody(**BODY)))
        assert await asyncio.to_thread(entered.wait, 5)
        start = asyncio.create_task(routes.start_screening_milestone(routes.MilestoneRunBody(**BODY)))
        await asyncio.sleep(0.05)
        assert not start.done()
        release.set()
        assert await pre is True
        assert await start == {'started': True}
    with patch.object(routes, '_storage', MagicMock()), patch.object(routes, '_milestone_coordinator', None), \
         patch.object(routes, '_current_run_id', None), patch.object(routes, '_fidelity_gate_ready', return_value=True), \
         patch.object(routes, 'llm_launch_preflight', side_effect=preflight), \
         patch.object(routes, '_start_llm_run_locked', side_effect=launch), \
         patch('backend.generator.milestone_runtime.build_productive_coordinator', side_effect=build) as builder:
        try:
            asyncio.run(race())
        finally:
            release.set()
        builder.assert_called_once()


def test_failed_coordinator_binding_is_readiness_not_config_error():
    app = FastAPI()
    app.include_router(routes.router)
    message = 'No se pudo inicializar la validación milestone; revisá el registro del servidor.'
    with patch.object(routes, '_storage', MagicMock()), patch.object(routes, '_milestone_coordinator', None), \
         patch.object(routes, '_current_run_id', None), patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_get_nautilus_venv_python', return_value='python'), \
         patch.object(routes, '_fidelity_gate_ready', return_value=True), \
         patch('backend.generator.milestone_runtime.build_productive_coordinator', side_effect=RuntimeError('failed')), \
         patch('backend.llm.factory.list_available_providers', return_value=[]), TestClient(app) as client:
        report = client.post('/api/generator/llm/preflight?lane=classic', json=BODY).json()
        assert report['ready'] is False
        assert report['launch']['milestone_configured'] is False
        assert report['launch']['coordinator_message'] == message
        assert message not in report['launch']['config_errors']
        response = client.post('/api/generator/llm/milestones', json=BODY)
        assert response.status_code == 503
        assert response.json()['detail'] == ('Fresh validation is not configured; set RTB_FIDELITY_GATES_SUMMARY '
                                               'to an existing fidelity summary before starting a milestone')


def test_generic_post_uses_existing_refresh_service():
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, '_fidelity_state', new_callable=AsyncMock, return_value={'status': 'running'}) as state, TestClient(app) as client:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: client.post('/api/generator/fidelity-gates'), range(2)))
    assert [r.status_code for r in responses] == [200, 200]
    assert state.await_count == 2
    assert all(call.kwargs == {'start': True} for call in state.await_args_list)


def test_two_posts_share_one_suite_and_ready_post_does_not_run_again(tmp_path, monkeypatch):
    from backend.generator import fidelity_refresh as fr
    from backend_nautilus.api import backtest_routes
    target = tmp_path / 'fidelity.json'
    monkeypatch.setenv('RTB_FIDELITY_GATES_SUMMARY', str(target))
    entered, release = threading.Event(), threading.Event()
    count = []
    def evidence(path):
        return json.loads(path.read_text()) if path.exists() else {'gate_status': 'untested'}
    def suite(candidate):
        count.append(1)
        entered.set()
        assert release.wait(5)
        candidate.write_text('{"gate_status":"passed"}')
        return 0
    def status_process(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=json.dumps(fr.status()))
    workers = []
    class Worker:
        def __init__(self, cmd, **kwargs):
            self.thread = threading.Thread(target=fr.refresh, args=(cmd[-1],))
            workers.append(self.thread)
            self.thread.start()
        def wait(self):
            self.thread.join()
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(fr, 'check_evidence', evidence), patch.object(fr, 'run_suite', suite), \
         patch.object(fr.subprocess, 'run', status_process), patch.object(fr.subprocess, 'Popen', Worker), \
         patch.object(routes, '_get_nautilus_venv_python', return_value='python'), TestClient(app) as client:
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(lambda _: client.post('/api/generator/fidelity-gates'), range(2)))
            assert all(r.status_code == 200 and r.json()['status'] == 'running' for r in responses)
            assert entered.wait(5)
        finally:
            release.set()
        for thread in workers:
            thread.join(timeout=5)
        assert count == [1]
        response = client.post('/api/generator/fidelity-gates')
        assert response.json()['status'] == 'ready'
        assert count == [1]


def test_milestone_still_refuses_missing_evidence():
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, '_milestone_coordinator', MagicMock()), \
         patch.object(routes, '_fidelity_gate_ready', return_value=False), TestClient(app) as client:
        response = client.post('/api/generator/llm/milestones', json=BODY)
    assert response.status_code == 400
    assert response.json()['detail'] == routes._FIDELITY_NOT_READY
