"""Associated Replay launch to Generator approval, with only dispatch simulated."""
import asyncio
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

YAML = '''name: probe
direction: LONG
required_conditions:
  - module: general
    indicator: vwap_position_5m
    operator: "=="
    value: "above"
    description: Price above VWAP
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
position_size:
  sizing_mode: fixed_usd
  fixed_usd_amount: 100
'''
START, END = '2026-09-02', '2026-10-12'


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['full', 'interior_gap', 'tampered', 'maker'])
async def test_associated_launch_and_promotion(tmp_path, monkeypatch, case):
    strategy_yaml = YAML + ('execution:\n  entry_order: limit\n  entry_timeout_seconds: 300\n' if case == 'maker' else '')
    seed_holdout_oi(monkeypatch, tmp_path / 'data', '2026-10-12')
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
    monkeypatch.setattr(routes, 'wait_for_generator_worker', AsyncMock(return_value=0))
    monkeypatch.setattr(routes, 'run_milestone_recovery_pass', AsyncMock())
    monkeypatch.setattr(backtest_routes, '_get_generator_storage', lambda: storage)
    monkeypatch.setattr(backtest_routes, '_RESULTS_DIR', tmp_path / 'results')
    monkeypatch.setattr(backtest_routes, '_LOGS_DIR', tmp_path / 'logs')
    monkeypatch.setattr(backtest_routes, '_DATA_DIR', tmp_path / 'data')
    monkeypatch.setattr(backtest_routes, '_REPLAY_TRACKING_DIR', tmp_path / 'results' / 'tracking')
    monkeypatch.setattr(backtest_routes, '_RUNS', {})
    days = [(date.fromisoformat(START) + timedelta(days=i)).isoformat() for i in range(41)]
    agg = tmp_path / 'data' / 'btcusdt' / 'aggTrades'
    agg.mkdir(parents=True, exist_ok=True)
    for day in days:
        (agg / f'{day}.parquet').touch()
    commands = []
    def dispatch(cmd, **kwargs):
        proc = MagicMock(pid=12345)
        if '--output' in cmd:
            commands.append(cmd)
            output = __import__('pathlib').Path(cmd[cmd.index('--output') + 1])
            processed = days.copy()
            if case == 'interior_gap':
                processed.remove('2026-09-20')
            metrics = {'result_class': 'VALIDATED', 'date_from': START, 'date_to': END,
                'processed_aggtrade_days_utc': processed, 'total_trades': 40,
                'profit_factor': 1.6, 'max_drawdown_pct': 8.0, 'win_rate': 55.0,
                'max_consecutive_losses': 4, 'avg_trade': 1.2, 'avg_win': 4.0,
                'avg_loss': -2.0, 'total_pnl': 48.0}
            for name, value in [('metrics.json', metrics), ('equity.json', [
                    {'timestamp': i, 'equity': 500.0 + i} for i in range(20)]), ('trades.json', [])]:
                (output / name).write_text(json.dumps(value), encoding='utf-8')
            proc.wait.return_value = 0
        else:
            proc.poll.return_value = None
        return proc
    monkeypatch.setattr(routes.subprocess, 'Popen', dispatch)
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(backtest_routes.router)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            launch = await client.post('/api/generator/llm/milestones', json={
                'strategy_brief': 'scalp', 'run_config': {'date_from': START, 'date_to': END,
                'initial_capital': 500, 'leverage': 5,
                **({'execution': {'entry_order': 'limit'}} if case == 'maker' else {})}})
            assert launch.status_code == 200, launch.text
            generator_id = launch.json()['run_id']
            config = await storage.get_run_config_dict(generator_id)
            assert config['holdout_window'] == {'date_from': '2026-10-06', 'date_to': END}
            if case == 'maker':
                status = await client.get(f'/api/generator/llm/milestones/{generator_id}')
                assert status.status_code == 200, status.text
                assert config['execution'] == status.json()['execution'] == {
                    'entry_order': 'limit', 'entry_timeout_seconds': 300,
                    'entry_offset_bps': 2.0, 'tp_order': 'limit_post_only',
                }
            cursor = await db._conn.execute("INSERT INTO generator_strategies (run_id, strategy_name, direction, yaml_content, passes_filters, fitness_json, created_at, result_class) VALUES (?, 'probe', 'LONG', ?, 1, '{}', '2026-01-01', 'SCREENING')", (generator_id, strategy_yaml))
            await db._conn.commit()
            strategy_id = cursor.lastrowid
            before = await client.get(f'/api/generator/strategies/{strategy_id}')
            assert before.status_code == 200, before.text
            response = await client.post('/api/nautilus/backtest/run', json={
                'yaml_content': strategy_yaml, 'date_from': START, 'date_to': END,
                'capital': 500, 'leverage': 5,
                'generator_association': {'strategy_id': strategy_id, 'generator_run_id': generator_id}})
            assert response.status_code == 200, response.text
            replay_id = response.json()['run_id']
            assert replay_id.startswith('naut_') and replay_id != generator_id
            assert len(commands) == 1
            command = commands[0]
            assert command[command.index('--from') + 1] == START
            assert command[command.index('--to') + 1] == END
            if case == 'maker':
                assert command[-2:] == ['--limit-fill-rule', 'cross']
            else:
                assert '--limit-fill-rule' not in command
            for _ in range(200):
                record = replay_tracking.load(tmp_path / 'results' / 'tracking', replay_id)
                if record and record['status'] == 'done':
                    break
                await asyncio.sleep(0.01)
            assert record['status'] == 'done'
            assert record['context']['generator_run_id'] == generator_id
            assert record['context']['strategy_id'] == strategy_id
            evidence = await client.get(f'/api/nautilus/backtest/runs/{replay_id}/result')
            assert evidence.status_code == 200, evidence.text
            assert evidence.json()['metrics']['processed_aggtrade_days_utc'] == (days if case != 'interior_gap' else [d for d in days if d != '2026-09-20'])
            if case == 'tampered':
                path = record['output_path'] / 'metrics.json'
                metrics = json.loads(path.read_text(encoding='utf-8'))
                metrics['total_pnl'] = 9999
                path.write_text(json.dumps(metrics), encoding='utf-8')
            promoted = await client.post(f'/api/generator/strategies/{strategy_id}/promote', json={'nautilus_run_id': replay_id})
            if case in ('full', 'maker'):
                assert promoted.status_code == 200, promoted.text
                assert promoted.json()['replay_approval']['verdict'] == 'APPROVED'
                assert promoted.json()['replay_approval']['date_to'] == END
            else:
                assert promoted.status_code == 422, promoted.text
                after = await client.get(f'/api/generator/strategies/{strategy_id}')
                assert after.status_code == 200, after.text
                assert after.json() == before.json()
    finally:
        await db.close()
