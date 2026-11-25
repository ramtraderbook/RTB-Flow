"""`auto-run --resume`: persisted classic configuration, fail-closed refusals, no provider."""
import asyncio
import json

import pytest

from scripts import llm_generator as cli
from backend.generator.llm_designer.models import LoopSummary, StopReason
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database

DESIGNER = {'provider': 'opencode_zen', 'model': 'm1', 'max_budget_usd': 2.5, 'max_failures': 4, 'patience': 6,
            'target_passed': 3, 'features': {'exploration_progress_v1': True, 'hypothesis_critic_v1': True}}


async def _seed(path, *, status='interrupted', designer=DESIGNER, request_id=None, milestone=False,
                nonce=None, use_nautilus=True, backtest_mode='precise', stop_reason=None):
    db = Database(str(path))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(run_id='r', strategy_brief='b', date_from='2026-01-01',
                                                date_to='2026-01-10', indicator_filters={'modules': ['general']}))
        config = await storage.get_run_config_dict('r')
        config['use_nautilus'] = use_nautilus
        if designer is not None:
            config['designer'] = designer
        await db._conn.execute(
            'UPDATE generator_runs SET config_json=?, status=?, request_id=?, worker_nonce=?, stop_reason=?, backtest_mode=?'
            ' WHERE run_id=?',
            (json.dumps(config), status, request_id, nonce, stop_reason, backtest_mode, 'r'))
        if milestone:
            await db._conn.execute(
                "INSERT INTO generator_milestones(run_id, state, state_version, next_rank, created_at, updated_at)"
                " VALUES ('r', 'GENERATING', 0, 1, 'x', 'x')")
        await db._conn.commit()
    finally:
        await db.close()


async def _status(path):
    db = Database(str(path))
    await db.connect()
    try:
        async with db._conn.execute('SELECT status FROM generator_runs WHERE run_id=?', ('r',)) as cur:
            return (await cur.fetchone())[0]
    finally:
        await db.close()


@pytest.fixture
def engine(monkeypatch):
    # Importing the engine builds Settings; synthetic test-only values, never real keys.
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    calls = []

    async def run_llm(self, run_config, designer_config, storage, output_dir='results', **kwargs):
        calls.append((run_config.run_id, designer_config, kwargs))
        return LoopSummary(run_id=run_config.run_id, stop_reason=StopReason.MAX_ITERATIONS)
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', run_llm)
    monkeypatch.setattr('backend.registry_bootstrap.build_backtest_registry', lambda: (None, None, None))
    return calls


def _args(path, *extra):
    return cli.build_parser().parse_args(['auto-run', '--run-id', 'r', '--db', str(path), '-q', '--resume', *extra])


def test_resume_uses_persisted_designer_configuration(tmp_path, engine, capsys):
    db = tmp_path / 'g.db'
    asyncio.run(_seed(db))
    assert asyncio.run(cli.cmd_auto_run(_args(db))) == 2
    (run_id, cfg, kwargs), = engine
    assert run_id == 'r' and cfg.provider == 'opencode_zen' and cfg.model == 'm1'
    assert (cfg.max_budget_usd, cfg.max_failures, cfg.patience, cfg.target_passed) == (2.5, 4, 6, 3)
    assert cfg.features.exploration_progress_v1 and cfg.features.hypothesis_critic_v1
    assert kwargs == {'use_nautilus': True, 'strategy_intent': None}
    assert capsys.readouterr().err == ''


@pytest.mark.parametrize('seed, message', [
    ({'milestone': True}, 'milestone'),
    ({'request_id': 'req-1'}, 'request'),
    ({'designer': None}, 'designer'),
    ({'designer': {**DESIGNER, 'features': {}}}, 'exploration_progress_v1'),
    ({'status': 'in_progress'}, 'not resumable'),
    ({'nonce': 'live-worker'}, 'not resumable'),
    ({'use_nautilus': False}, 'legacy'),
])
def test_resume_refuses_without_provider_call_or_mutation(tmp_path, engine, capsys, seed, message):
    db = tmp_path / 'g.db'
    asyncio.run(_seed(db, **seed))
    before = asyncio.run(_status(db))
    assert asyncio.run(cli.cmd_auto_run(_args(db))) == 1
    out = capsys.readouterr()
    assert engine == [] and out.out == ''
    assert out.err.startswith('[ERROR] auto-run --resume: ') and message in out.err
    assert asyncio.run(_status(db)) == before


def test_resume_claim_is_exclusive(tmp_path):
    db_path = tmp_path / 'g.db'
    asyncio.run(_seed(db_path))

    async def claim_twice():
        db = Database(str(db_path))
        await db.connect()
        try:
            storage = GeneratorStorage(db)
            return [await storage.claim_classic_resume('r', 'a' * 32), await storage.claim_classic_resume('r', 'b' * 32)]
        finally:
            await db.close()
    assert asyncio.run(claim_twice()) == [True, False]
    assert asyncio.run(_status(db_path)) == 'in_progress'


@pytest.mark.parametrize('prompt_args, uses_v2', [([], True), (['--prompt-version', 'v1'], False)])
def test_auto_run_without_resume_keeps_cli_designer_arguments(tmp_path, monkeypatch, prompt_args, uses_v2):
    db = tmp_path / 'g.db'
    asyncio.run(_seed(db))
    captured = []

    class Iterator:
        def __init__(self, run_config, designer_config, storage, indicator_registry):
            captured.append(designer_config)

        async def run(self, data_dir, output_dir):
            return LoopSummary(run_id='r', stop_reason=StopReason.MAX_ITERATIONS)
    monkeypatch.setattr('backend.generator.llm_designer.StrategyIterator', Iterator)
    monkeypatch.setattr('backend.registry_bootstrap.build_backtest_registry', lambda: (None, None, None))
    args = cli.build_parser().parse_args(['auto-run', '--run-id', 'r', '--db', str(db), '-q', '--max-budget', '0.5', *prompt_args])
    assert asyncio.run(cli.cmd_auto_run(args)) == 2
    assert captured[0].max_budget_usd == 0.5
    assert captured[0].features.system_prompt_v2_v1 is uses_v2
    assert (captured[0].provider, captured[0].model) == ('opencode_zen', 'deepseek-v4.1-flash')
    assert not captured[0].features.exploration_progress_v1
    assert asyncio.run(_status(db)) == 'interrupted'


@pytest.mark.parametrize('kind', ['unfinished', 'invalid_cost'])
def test_resume_refusal_preserves_complete_record(tmp_path, engine, capsys, kind):
    path = tmp_path / 'g.db'
    asyncio.run(_seed(path, status='completed'))

    async def setup_and_snapshot():
        db = Database(str(path))
        await db.connect()
        try:
            storage = GeneratorStorage(db)
            await db._conn.execute("UPDATE generator_runs SET completed_at='done', updated_at='old', stop_reason='old' WHERE run_id='r'")
            if kind == 'unfinished':
                await storage.upsert_llm_iteration_early('r', 1, 'backtesting', yaml_content='x')
            else:
                await storage.upsert_llm_iteration_early('r', 1, 'fail_parse', yaml_content='x')
                await db._conn.execute("UPDATE llm_iterations SET cost_usd='inf' WHERE run_id='r'")
            await db._conn.commit()
            return await storage.get_run_detail('r')
        finally:
            await db.close()

    async def snapshot():
        db = Database(str(path))
        await db.connect()
        try:
            return await GeneratorStorage(db).get_run_detail('r')
        finally:
            await db.close()

    before = asyncio.run(setup_and_snapshot())
    assert asyncio.run(cli.cmd_auto_run(_args(path))) == 1
    assert capsys.readouterr().err.startswith('[ERROR] auto-run --resume: ')
    assert asyncio.run(snapshot()) == before
    assert not engine


def test_cli_live_lease_and_terminal_reclaim(tmp_path, engine, monkeypatch):
    from fastapi import HTTPException
    from backend.api import generator_routes

    path = tmp_path / 'g.db'
    asyncio.run(_seed(path, status='completed'))
    results = []

    async def run_llm(self, run_config, designer_config, storage, output_dir='results', **kwargs):
        monkeypatch.setattr(generator_routes, '_get_storage', lambda: storage)
        monkeypatch.setattr(generator_routes, '_current_run_id', None)
        with pytest.raises(HTTPException) as exc:
            await generator_routes.resolve_interrupted_classic('r')
        results.append(exc.value.status_code)
        assert 'Live worker lease held' in exc.value.detail
        assert await cli.cmd_auto_run(_args(path)) == 1
        await storage.mark_run_completed('r', final_status='completed', best_fitness=0, passed_count=0, failed_count=0)
        return LoopSummary(run_id='r', stop_reason=StopReason.MAX_ITERATIONS)

    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', run_llm)
    assert asyncio.run(cli.cmd_auto_run(_args(path))) == 2
    assert asyncio.run(cli.cmd_auto_run(_args(path))) == 2
    assert results == [409, 409]


def test_real_engine_invalid_provider_preserves_terminal_snapshot(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    monkeypatch.setattr('backend.registry_bootstrap.build_backtest_registry', lambda: (None, None, None))
    path = tmp_path / 'g.db'
    asyncio.run(_seed(path, status='completed', designer={**DESIGNER, 'provider': 'invalid-provider'}))

    async def detail():
        db = Database(str(path))
        await db.connect()
        try:
            return await GeneratorStorage(db).get_run_detail('r')
        finally:
            await db.close()
    before = asyncio.run(detail())
    assert asyncio.run(cli.cmd_auto_run(_args(path))) == 1
    assert capsys.readouterr().err.startswith('[ERROR] auto-run --resume: ')
    assert asyncio.run(detail()) == before


def test_preloop_failure_restores_terminal_snapshot(tmp_path, engine, monkeypatch, capsys):
    path = tmp_path / 'g.db'
    asyncio.run(_seed(path, status='completed'))

    async def detail():
        db = Database(str(path))
        await db.connect()
        try:
            return await GeneratorStorage(db).get_run_detail('r')
        finally:
            await db.close()

    before = asyncio.run(detail())
    async def boom(self, *args, **kwargs):
        raise ValueError('provider setup failed')
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', boom)
    assert asyncio.run(cli.cmd_auto_run(_args(path))) == 1
    assert '[ERROR] auto-run --resume: provider setup failed' in capsys.readouterr().err
    assert asyncio.run(detail()) == before


def test_resume_failure_before_completion_releases_claim(tmp_path, engine, monkeypatch, capsys):
    db = tmp_path / 'g.db'
    asyncio.run(_seed(db))

    async def boom(self, *args, **kwargs):
        raise RuntimeError('synthetic engine failure')
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', boom)
    assert asyncio.run(cli.cmd_auto_run(_args(db))) == 1
    assert 'synthetic engine failure' in capsys.readouterr().err
    # Not left stuck as active: it can be inspected and resumed again later.
    assert asyncio.run(_status(db)) == 'interrupted'


def test_resumed_run_records_its_own_stop_reason(tmp_path, engine, monkeypatch):
    db = tmp_path / 'g.db'
    asyncio.run(_seed(db, status='failed', stop_reason='error'))

    async def run_llm(self, run_config, designer_config, storage, output_dir='results', **kwargs):
        # The real loop marks itself started and finalizes the run (without stop_reason).
        storage._classic_resume_loop_started()
        await storage.mark_run_completed(run_id='r', final_status='completed', best_fitness=0.0,
                                         passed_count=0, failed_count=1)
        return LoopSummary(run_id='r', stop_reason=StopReason.MAX_FAILURES)
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', run_llm)
    assert asyncio.run(cli.cmd_auto_run(_args(db))) == 2

    async def row():
        conn = Database(str(db))
        await conn.connect()
        try:
            async with conn._conn.execute('SELECT status, stop_reason, worker_nonce FROM generator_runs WHERE run_id=?', ('r',)) as cur:
                return tuple(await cur.fetchone())
        finally:
            await conn.close()
    assert asyncio.run(row()) == ('completed', 'max_failures', None)


def test_resume_of_retired_full_mode_run_fails_loud_before_claim(tmp_path, engine, capsys):
    db = tmp_path / 'g.db'
    asyncio.run(_seed(db, backtest_mode='full'))
    assert asyncio.run(cli.cmd_auto_run(_args(db))) == 1
    out = capsys.readouterr()
    assert engine == [] and "backtest_mode='full' RETIRADO" in out.err
    assert asyncio.run(_status(db)) == 'interrupted'


async def _flags(path):
    db = Database(str(path))
    await db.connect()
    try:
        async with db._conn.execute('SELECT stop_requested, pause_requested FROM generator_runs WHERE run_id=?', ('r',)) as cur:
            return tuple(await cur.fetchone())
    finally:
        await db.close()


async def _set(path, sql, params=()):
    db = Database(str(path))
    await db.connect()
    try:
        await db._conn.execute(sql, params)
        await db._conn.commit()
    finally:
        await db.close()


def test_resume_clears_stale_stop_flags_and_runs_the_db_watcher(tmp_path, engine, monkeypatch):
    db = tmp_path / 'g.db'
    asyncio.run(_seed(db))
    asyncio.run(_set(db, 'UPDATE generator_runs SET stop_requested=1, pause_requested=1 WHERE run_id=?', ('r',)))
    seen = {}

    async def watcher(conn, run_id, engine_obj, interval=5.0):
        seen['watched'] = run_id
        await asyncio.sleep(3600)
    monkeypatch.setattr('backend.generator.run_control_watcher.watch_run_control', watcher)

    async def run_llm(self, run_config, designer_config, storage, output_dir='results', **kwargs):
        async with storage._db._conn.execute('SELECT stop_requested, pause_requested FROM generator_runs WHERE run_id=?', ('r',)) as cur:
            seen['flags_during_run'] = tuple(await cur.fetchone())
        return LoopSummary(run_id='r', stop_reason=StopReason.MAX_ITERATIONS)
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', run_llm)
    assert asyncio.run(cli.cmd_auto_run(_args(db))) == 2
    assert seen == {'watched': 'r', 'flags_during_run': (0, 0)}


def test_pre_loop_failure_restores_original_control_flags(tmp_path, engine, monkeypatch):
    db = tmp_path / 'g.db'
    asyncio.run(_seed(db))
    asyncio.run(_set(db, 'UPDATE generator_runs SET stop_requested=1 WHERE run_id=?', ('r',)))

    async def boom(self, *args, **kwargs):
        raise RuntimeError('synthetic failure before the loop')
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', boom)
    assert asyncio.run(cli.cmd_auto_run(_args(db))) == 1
    assert asyncio.run(_flags(db)) == (1, 0)


def test_discard_unfinished_converts_orphan_rows_only_after_owning_the_run(tmp_path, engine, monkeypatch, capsys):
    db = tmp_path / 'g.db'
    asyncio.run(_discard_fixture(db))
    # Without the explicit flag the resume still refuses and changes nothing.
    assert asyncio.run(cli.cmd_auto_run(_args(db))) == 1
    assert 'unfinished iteration' in capsys.readouterr().err and engine == []
    async def run(self, run_config, designer_config, storage, **kwargs):
        engine.append(True)
        storage._classic_resume_loop_started()
        return LoopSummary(run_id='r', stop_reason=StopReason.MAX_ITERATIONS)
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', run)
    assert asyncio.run(cli.cmd_auto_run(_args(db, '--discard-unfinished', '--unrecorded-cost', '0.5'))) == 2
    err = capsys.readouterr().err
    assert 'discarded 1 unfinished iteration' in err and 'cost' in err
    assert len(engine) == 1

    async def row():
        conn = Database(str(db))
        await conn.connect()
        try:
            async with conn._conn.execute("SELECT outcome, rejection_layer FROM llm_iterations WHERE run_id='r' AND iteration=2") as cur:
                return tuple(await cur.fetchone())
        finally:
            await conn.close()
    assert asyncio.run(row()) == ('fail_backtest', 'interrupted')


async def _discard_fixture(path, extra=None, cost=0.8):
    await _seed(path)
    db = Database(str(path))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.upsert_llm_iteration_early('r', 1, 'fail_parse', yaml_content='done')
        await db._conn.execute('UPDATE llm_iterations SET cost_usd=? WHERE run_id=? AND iteration=1', (cost, 'r'))
        await storage.upsert_llm_iteration_early('r', 2, 'backtesting', yaml_content='orphan')
        if extra:
            await storage.upsert_llm_iteration_early('r', 3, extra, yaml_content='unknown')
        await db._conn.commit()
    finally:
        await db.close()


async def _full_snapshot(path):
    db = Database(str(path))
    await db.connect()
    try:
        async with db._conn.execute('SELECT * FROM generator_runs WHERE run_id=?', ('r',)) as cur:
            run = tuple(await cur.fetchone())
        async with db._conn.execute('SELECT * FROM llm_iterations WHERE run_id=? ORDER BY iteration', ('r',)) as cur:
            rows = [tuple(row) for row in await cur.fetchall()]
        return run, rows
    finally:
        await db.close()


@pytest.mark.parametrize('extra,cost', [('weird', 0.8), ('null', 0.8), ('inf', 0.8)])
def test_discard_preflight_is_read_only(tmp_path, engine, extra, cost):
    path = tmp_path / 'g.db'
    asyncio.run(_discard_fixture(path, extra if extra not in ('null', 'inf') else None, cost))
    if extra == 'null':
        asyncio.run(_set(path, 'UPDATE llm_iterations SET outcome=NULL WHERE run_id=? AND iteration=2', ('r',)))
    elif extra == 'inf':
        asyncio.run(_set(path, "UPDATE llm_iterations SET cost_usd='inf' WHERE run_id=? AND iteration=2", ('r',)))
    before = asyncio.run(_full_snapshot(path))
    assert asyncio.run(cli.cmd_auto_run(_args(path, '--discard-unfinished', '--unrecorded-cost', '0.5'))) == 1
    assert asyncio.run(_full_snapshot(path)) == before
    assert not engine


def test_discard_preloop_failure_restores_rows_and_run(tmp_path, engine, monkeypatch):
    path = tmp_path / 'g.db'
    asyncio.run(_discard_fixture(path))
    before = asyncio.run(_full_snapshot(path))
    async def boom(self, *args, **kwargs):
        raise RuntimeError('pre-loop failure')
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', boom)
    assert asyncio.run(cli.cmd_auto_run(_args(path, '--discard-unfinished', '--unrecorded-cost', '0.5'))) == 1
    assert asyncio.run(_full_snapshot(path)) == before


def test_discard_charges_estimate_and_stops_at_budget(tmp_path, engine, monkeypatch):
    from backend.generator.llm_designer.exploration_checkpoint import restore_totals
    path = tmp_path / 'g.db'
    asyncio.run(_discard_fixture(path))
    async def budget():
        db = Database(str(path))
        await db.connect()
        try:
            storage = GeneratorStorage(db)
            config = await storage.get_run_config_dict('r')
            config['designer']['max_budget_usd'] = 1.5
            await db._conn.execute('UPDATE generator_runs SET config_json=? WHERE run_id=?', (json.dumps(config), 'r'))
            await db._conn.commit()
        finally:
            await db.close()
    asyncio.run(budget())
    seen = {}
    async def run(self, run_config, designer_config, storage, **kwargs):
        rows = await storage.get_run_iterations('r')
        seen['rows'] = rows
        seen['cost'] = restore_totals('r', rows)['cost_usd']
        storage._classic_resume_loop_started()
        seen['stop'] = StopReason.BUDGET_EXCEEDED if seen['cost'] >= designer_config.max_budget_usd else StopReason.MAX_ITERATIONS
        return LoopSummary(run_id='r', stop_reason=seen['stop'])
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', run)
    assert asyncio.run(cli.cmd_auto_run(_args(path, '--discard-unfinished', '--unrecorded-cost', '0.5'))) == 2
    orphan = next(row for row in seen['rows'] if row['iteration'] == 2)
    assert orphan['outcome'] == 'fail_backtest' and orphan['rejection_layer'] == 'interrupted'
    assert orphan['cost_usd'] == 0.8 and seen['cost'] == pytest.approx(1.6)
    assert orphan['rejection_details']['payload']['cost_usd_charged'] == 0.8
    assert seen['stop'] == StopReason.BUDGET_EXCEEDED


@pytest.mark.parametrize('value', [None, '0', '-1', 'nan', 'inf', 'nonsense'])
def test_operator_bound_refused_before_claim(tmp_path, engine, capsys, value):
    path = tmp_path / 'g.db'
    asyncio.run(_discard_fixture(path))
    before = asyncio.run(_full_snapshot(path))
    flags = ['--discard-unfinished'] + ([] if value is None else ['--unrecorded-cost', value])
    assert asyncio.run(cli.cmd_auto_run(_args(path, *flags))) == 1
    assert '--unrecorded-cost' in capsys.readouterr().err
    assert asyncio.run(_full_snapshot(path)) == before and not engine


@pytest.mark.parametrize('history,value,charged,source', [(0.8, 1.2, 1.2, 'operator_bound'), (0.8, 0.2, 0.8, 'historical_max'), (None, 0.4, 0.4, 'operator_bound')])
def test_operator_bound_charged(tmp_path, engine, monkeypatch, history, value, charged, source):
    from backend.generator.llm_designer.exploration_checkpoint import restore_totals
    path = tmp_path / 'g.db'
    asyncio.run(_discard_fixture(path, cost=history))
    seen = {}
    async def run(self, run_config, designer_config, storage, **kwargs):
        rows = await storage.get_run_iterations('r')
        seen['row'] = next(r for r in rows if r['iteration'] == 2)
        seen['total'] = restore_totals('r', rows)['cost_usd']
        storage._classic_resume_loop_started()
        return LoopSummary(run_id='r', stop_reason=StopReason.MAX_ITERATIONS)
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', run)
    assert asyncio.run(cli.cmd_auto_run(_args(path, '--discard-unfinished', '--unrecorded-cost', str(value)))) == 2
    assert seen['row']['cost_usd'] == charged
    assert seen['row']['rejection_details']['payload'] == {'cost_usd_charged': charged, 'cost_source': source, 'operator_value': value}
    assert seen['total'] == pytest.approx((history or 0) + charged)


def test_unrecorded_cost_requires_discard(tmp_path, capsys):
    path = tmp_path / 'g.db'
    asyncio.run(_seed(path))
    before = asyncio.run(_full_snapshot(path))
    assert asyncio.run(cli.cmd_auto_run(_args(path, '--unrecorded-cost', '1'))) == 1
    assert '--discard-unfinished' in capsys.readouterr().err
    assert asyncio.run(_full_snapshot(path)) == before


def test_discard_unfinished_requires_resume(tmp_path, capsys):
    db = tmp_path / 'g.db'
    asyncio.run(_seed(db))
    args = cli.build_parser().parse_args(['auto-run', '--run-id', 'r', '--db', str(db), '-q', '--discard-unfinished'])
    assert asyncio.run(cli.cmd_auto_run(args)) == 1
    assert capsys.readouterr().err == '[ERROR] --discard-unfinished requires --resume\n'
