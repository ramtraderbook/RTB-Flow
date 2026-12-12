"""Synthetic end-to-end date binding; no replay or generator worker is run."""
import json
from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.tests.generator.holdout_oi_test_helpers import seed_holdout_oi
from backend.api import generator_routes as routes
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from backend_nautilus.api import backtest_routes, replay_tracking


YAML = 'name: probe\ndirection: LONG\n'
REQUEST = {'strategy_brief': 'scalp', 'run_config': {
    'date_from': '2026-09-02', 'date_to': '2026-10-12',
    'initial_capital': 500, 'leverage': 5}}


def _replay(root, run_id, start, end, actual_end, actual_start=None, missing_date=False, coverage='complete', generator_run_id=None, strategy_id=None, result_class='VALIDATED', profit_factor=1.6):
    """Publish synthetic completed output through the real tracking receipt."""
    output = root / ('output_' + run_id)
    output.mkdir()
    metrics = {'result_class': result_class, 'date_from': start, 'date_to': actual_end,
        'total_trades': 40, 'profit_factor': profit_factor, 'max_drawdown_pct': 8.0,
        'win_rate': 55.0, 'max_consecutive_losses': 4, 'avg_trade': 1.2,
        'avg_win': 4.0, 'avg_loss': -2.0, 'total_pnl': 48.0}
    days = [(date.fromisoformat(start) + timedelta(days=i)).isoformat()
            for i in range((date.fromisoformat(end) - date.fromisoformat(start)).days + 1)]
    if coverage != 'missing':
        metrics['processed_aggtrade_days_utc'] = {
            'complete': days, 'gap': days[:-1], 'extra': days + ['2026-10-13'],
            'duplicate': days + [days[-1]], 'malformed': 'not-a-list',
            'unsorted': list(reversed(days)), 'empty': [],
        }[coverage]
    if actual_start is not None:
        metrics['date_from'] = actual_start
    if missing_date:
        metrics.pop('date_from')
    for name, value in [('metrics.json', metrics), ('equity.json', [
        {'timestamp': i, 'equity': 500.0 + i} for i in range(20)]), ('trades.json', [])]:
        (output / name).write_text(json.dumps(value), encoding='utf-8')
    (output / 'probe.yaml').write_text(YAML, encoding='utf-8')
    context = {'generator_run_id': generator_run_id, 'strategy_id': strategy_id,
        'date_from': start, 'date_to': end, 'capital': 500, 'leverage': 5,
        'slippage_pct': 0.01, 'fees_pct': 0.055, 'maker_fees_pct': 0.02,
        'execution_mode': 'nautilus_trade_fill', 'cache_mode': 'none',
        'yaml_fingerprint': backtest_routes.yaml_identity_fingerprint(YAML)}
    tracking = root / 'tracking'
    replay_tracking.create(tracking, run_id, context, output, 'probe')
    replay_tracking.finish(tracking, run_id, 'done')
    assert replay_tracking.load(tracking, run_id)['status'] == 'done'


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['preflight', 'design', 'full', 'actual_mismatch', 'start_mismatch', 'missing_date', 'legacy', 'missing', 'gap', 'extra', 'duplicate', 'malformed', 'unsorted', 'empty', 'wrong_owner', 'wrong_strategy', 'invalid_class', 'rejected', 'tampered'])
async def test_milestone_public_paths_full_requested_window(tmp_path, monkeypatch, case):
    seed_holdout_oi(monkeypatch, tmp_path / 'holdout', '2026-10-12')
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', MagicMock(data_dir=str(tmp_path)))
    monkeypatch.setattr(routes, '_milestone_coordinator', object())
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_guard_unresolved_classic', AsyncMock())
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **k: None)
    def catalog(config, *args, **kwargs):
        config.catalog_snapshot['allowed_catalog'] = {'orderflow': []}
        return {}
    monkeypatch.setattr(routes, '_populate_runtime_catalog', catalog)
    monkeypatch.setattr(routes, '_resolve_llm_logs_root', lambda: str(tmp_path))
    process = MagicMock(pid=12345)
    process.poll.return_value = None
    monkeypatch.setattr(routes.subprocess, 'Popen', lambda *a, **k: process)
    monkeypatch.setattr(routes, 'wait_for_generator_worker', AsyncMock(return_value=0))
    monkeypatch.setattr(routes, 'run_milestone_recovery_pass', AsyncMock())
    monkeypatch.setattr(backtest_routes, '_REPLAY_TRACKING_DIR', tmp_path / 'tracking')
    monkeypatch.setattr(backtest_routes, '_RUNS', {})
    app = FastAPI()
    app.include_router(routes.router)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            launch = await client.post('/api/generator/llm/milestones', json=REQUEST)
            assert launch.status_code == 200, launch.text
            run_id = launch.json()['run_id']
            config = await storage.get_run_config_dict(run_id)
            assert config['design_window'] == {'date_from': '2026-09-02', 'date_to': '2026-10-05'}
            assert config['holdout_window'] == {'date_from': '2026-10-06', 'date_to': REQUEST['run_config']['date_to']}
            cursor = await db._conn.execute(
                "INSERT INTO generator_strategies (run_id, strategy_name, direction, yaml_content, passes_filters, fitness_json, created_at, result_class) VALUES (?, 'probe', 'LONG', ?, 1, '{}', '2026-01-01', 'SCREENING')", (run_id, YAML))
            await db._conn.commit()
            strategy_id = cursor.lastrowid
            if case == 'legacy':
                config.pop('holdout_window', None)
                config.pop('design_window', None)
                config['date_to'] = REQUEST['run_config']['date_to']
                await db._conn.execute('UPDATE generator_runs SET config_json=? WHERE run_id=?', (json.dumps(config), run_id))
                await db._conn.commit()
            before = await storage.get_strategy_by_id(strategy_id)
            if case in ('preflight', 'legacy'):
                preflight = await client.get(f'/api/generator/strategies/{strategy_id}/replay-approval-preflight')
                assert preflight.status_code == 200, preflight.text
                assert preflight.json()['ready'] is True
                assert (preflight.json()['date_from'], preflight.json()['date_to']) == (
                    REQUEST['run_config']['date_from'], REQUEST['run_config']['date_to'])
                if case == 'preflight':
                    return
            end = '2026-10-05' if case == 'design' else '2026-10-12'
            actual_end = '2026-10-05' if case == 'actual_mismatch' else end
            _replay(tmp_path, 'naut_proof', '2026-09-02', end, actual_end,
                    actual_start='2026-09-03' if case == 'start_mismatch' else None,
                    missing_date=case == 'missing_date',
                    generator_run_id='other' if case == 'wrong_owner' else run_id,
                    strategy_id=strategy_id + 1 if case == 'wrong_strategy' else strategy_id,
                    result_class='SCREENING' if case == 'invalid_class' else 'VALIDATED',
                    profit_factor=0.5 if case == 'rejected' else 1.6,
                    coverage=case if case in ('missing', 'gap', 'extra', 'duplicate', 'malformed', 'unsorted', 'empty') else 'complete')
            if case == 'tampered':
                (tmp_path / 'output_naut_proof' / 'metrics.json').write_text('{}', encoding='utf-8')
            original_load = replay_tracking.load
            loads = []
            def observed_load(*args, **kwargs):
                loads.append(kwargs.get('materialize', False))
                return original_load(*args, **kwargs)
            monkeypatch.setattr(replay_tracking, 'load', observed_load)
            if case != 'tampered':
                def no_diagnostic(_run_id):
                    raise AssertionError('verified evidence must not consult diagnostic state')
                monkeypatch.setattr(backtest_routes, 'get_run_validation_state', no_diagnostic)
            response = await client.post(f'/api/generator/strategies/{strategy_id}/promote', json={'nautilus_run_id': 'naut_proof'})
            if case != 'tampered':
                assert loads == [True]
            if case in ('design', 'actual_mismatch', 'start_mismatch', 'missing_date', 'missing', 'gap', 'extra', 'duplicate', 'malformed', 'unsorted', 'empty', 'wrong_owner', 'wrong_strategy', 'invalid_class', 'tampered'):
                assert response.status_code == 422, response.text
                if case == 'design':
                    assert response.json()['detail']['error'] == 'PROMOTION_WINDOW_MISMATCH'
                assert await storage.get_strategy_by_id(strategy_id) == before
            else:
                assert response.status_code == 200, response.text
                approval = response.json()['replay_approval']
                assert approval['verdict'] == ('REJECTED' if case == 'rejected' else 'APPROVED')
                assert (approval['date_from'], approval['date_to']) == (REQUEST['run_config']['date_from'], REQUEST['run_config']['date_to'])
                assert json.loads((await storage.get_strategy_by_id(strategy_id))['fitness_json'])['replay_approval'] == approval
    finally:
        await db.close()
