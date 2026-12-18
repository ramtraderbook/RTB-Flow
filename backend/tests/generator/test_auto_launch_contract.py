import asyncio
import hashlib
import json
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import FastAPI

from backend.api import generator_routes as routes
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database

PROBE_DIR = Path(__file__).resolve().parent / 'fixtures' / 'auto_launch_contract'
TREE = 'work'
WINDOW = {'date_from': '2026-09-01', 'date_to': '2026-09-30'}
VOLATILE = {'created_at', 'completed_at', 'updated_at', 'started_at', 'worker_pid',
            'launch_nonce', 'launch_started_at', 'worker_heartbeat_at'}


def canonical(value, run_id):
    if isinstance(value, dict):
        return {k: canonical(v, run_id) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, list):
        return [canonical(v, run_id) for v in value]
    return '<run>' if value == run_id else value


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,endpoint', [('auto', 'run'), ('auto_maker', 'run'), ('manual', 'run-manual'), ('manual_in_run', 'run'), ('llm', 'llm/runs')])
async def test_launch_and_actual_watcher(kind, endpoint, tmp_path, monkeypatch):
    db_path = tmp_path / 'run.sqlite3'
    db = Database(str(db_path))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    proc, manager, engine = MagicMock(pid=32131), MagicMock(), MagicMock()
    proc.poll.return_value = None
    engine.data_dir = str(tmp_path)
    engine.combinator.generate_auto.return_value = [{'name': 'Fixture', 'direction': 'LONG'}]
    engine.combinator.generate_manual.return_value = engine.combinator.generate_auto.return_value
    gate = asyncio.Event()

    async def worker_exit(worker):
        assert worker is proc
        await gate.wait()
        return 0

    for name, value in {
        '_engine': engine, '_storage': storage, '_ws_manager': manager,
        '_current_run_id': None, '_current_process': None, '_current_task': None,
        '_get_nautilus_venv_python': lambda: 'never-exec',
        '_fidelity_gate_ready': lambda: True,
        '_ensure_nautilus_cache_coverage_or_400': lambda *a, **k: None,
        '_validate_manual_yaml_or_raise': lambda *args: None,
        '_resolve_llm_logs_root': lambda: str(tmp_path),
        '_partition_screenable_strategies': lambda candidates, **k: (candidates, 0, [], 0),
        '_launch_nautilus_worker': lambda *a: (proc, str(tmp_path / 'stub-worker.log')),
        'wait_for_generator_worker': worker_exit,
        'build_allowed_catalog_from_registry': lambda **kw: {'orderflow': [
            {'name': 'trade_aware', 'module': 'orderflow', 'type': 'float', 'description': 'fixture'},
        ]},
    }.items():
        monkeypatch.setattr(routes, name, value)
    monkeypatch.setattr(routes.subprocess, 'Popen', lambda *a, **kw: proc)
    body = ({'mode': 'auto', **WINDOW, 'combinator': {'max_strategies': 10}} if kind == 'auto' else
            {'yaml_content': 'name: Fixture\ndirection: LONG\n', **WINDOW} if kind == 'manual' else
            {'mode': 'manual', 'manual_yaml': 'name: Fixture\ndirection: LONG\n', **WINDOW} if kind == 'manual_in_run' else
            {'strategy_brief': 'Trade order flow', 'run_config': {**WINDOW, 'indicator_filters': {'modules': ['orderflow']}}})
    if kind == 'auto_maker':
        engine.combinator.generate_auto.return_value = [
            {'name': 'Fixture', 'direction': 'LONG'},
            {'name': 'Second', 'direction': 'SHORT'},
        ]
        body = {'mode': 'auto', **WINDOW, 'combinator': {'max_strategies': 10},
                'execution': {'entry_order': 'limit', 'entry_offset_bps': 0, 'tp_order': 'limit'}}
    app = FastAPI()
    app.include_router(routes.router)
    task = None
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://probe/api/generator/') as client:
            if kind == 'auto':
                def digest():
                    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (db_path, db_path.with_suffix('.sqlite3-wal')) if p.exists()}
                before = digest()
                rejected = await client.post('run', json={**body, 'use_nautilus': False})
                assert rejected.status_code == 400
                assert digest() == before
            started = await client.post(endpoint, json=body)
            assert started.status_code == 200, started.text
            run_id = started.json()['run_id']
            task = routes._current_task
            assert isinstance(task, asyncio.Task)
            status = await client.get('status')
            assert status.status_code == 200
            row = await storage.get_run_detail(run_id)
            config = json.loads(row['config_json'])
            row_fields = {key: row.get(key) for key in ('mode', 'run_type', 'backtest_mode', 'date_from', 'date_to', 'total_tested', 'total_passed', 'total_failed')}
            assert db._conn is not None
            await db._conn.execute("UPDATE generator_runs SET status='completed', total_generated=13, total_tested=10, total_passed=2, total_failed=8, passed_count=2, failed_count=8, elapsed_seconds=87.29, best_fitness=0.625 WHERE run_id=?", (run_id,))
            await db._conn.commit()
            gate.set()
            await task
            ws = manager.send_generator_progress.call_args.args[0]
            listed = await client.get('runs')
            assert listed.status_code == 200
            listing = next(r for r in listed.json() if r['run_id'] == run_id)
            snapshot = canonical({'row': row_fields, 'list': listing, 'status': status.json(), 'ws': ws,
                                  'id_prefix': 'gen_manual_' if run_id.startswith('gen_manual_') else 'gen_' if run_id.startswith('gen_') else 'llm_',
                                  'screening_config': {k: config[k] for k in ('mode', 'combinator', 'generated_strategies', 'fitness_targets', 'use_nautilus', 'effective_fitness_targets', 'screening_gates', 'result_class', 'cache_mode', 'cache_source', 'result_usage', 'min_profit_factor', 'max_drawdown_pct', 'min_trades', 'min_win_rate', 'max_consecutive_losses', 'min_avg_trade_pnl', 'min_avg_trade_pnl_enabled', 'max_stagnation_pct', 'fees_pct') if k in config}}, run_id)
            if kind != 'llm':
                assert (ws['tested'], ws['passed'], ws['failed'], ws['elapsed_seconds']) == (10, 2, 8, 87.29)
            if kind == 'auto_maker':
                import yaml

                execution = {'entry_order': 'limit', 'entry_offset_bps': 0.0,
                             'entry_timeout_seconds': 300, 'tp_order': 'limit'}
                assert config['execution'] == listing['execution'] == execution
                assert len(config['generated_strategies']) == 2
                assert all(yaml.safe_load(item['yaml'])['execution'] == execution
                           for item in config['generated_strategies'])
            elif TREE == 'work':
                baseline = json.loads((PROBE_DIR / f'baseline-{kind}.json').read_text(encoding='utf8'))
                assert snapshot['list'].pop('launch_mode', None) == ({'manual_in_run': 'manual', 'llm': None}.get(kind, kind))
                if kind == 'auto':
                    for surface in ('row', 'list'):
                        assert (baseline[surface]['mode'], baseline[surface]['run_type']) == ('manual', 'manual')
                        assert (snapshot[surface]['mode'], snapshot[surface]['run_type']) == ('auto', 'auto')
                        baseline[surface].update(mode='auto', run_type='auto')
                assert snapshot == baseline
    finally:
        gate.set()
        if task is not None:
            await task
        await db.close()


@pytest.mark.asyncio
async def test_legacy_config_is_disclosed_without_relabeling(tmp_path):
    db = Database(str(tmp_path / 'history.sqlite3'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    try:
        cases = {'auto': '{"mode":"auto"}', 'manual': '{"mode":"manual"}',
                 'invalid': '{not json', 'scalar': '[]', 'unknown': '{"mode":"llm"}'}
        for name, config in cases.items():
            await storage.save_manual_run_config(f'gen_{name}', config)
        rows = {r['run_id']: r for r in await storage.get_runs()}
        for name in cases:
            row = rows[f'gen_{name}']
            assert (row['mode'], row['run_type']) == ('manual', 'manual')
            assert 'config_json' not in row
            if TREE == 'work':
                assert 'launch_mode' in row
                assert row['launch_mode'] == (name if name in ('auto', 'manual') else None)
            else:
                assert 'launch_mode' not in row
    finally:
        await db.close()
