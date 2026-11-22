"""Cross-run identity is based only on persisted evaluated strategies."""
import pytest
import yaml
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from backend.generator.llm_designer.iterator import StrategyIterator, _apply_position_size_override
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.models import LLMRunConfig
from backend.generator.rejection_funnel import build_rejection_funnel

from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest.mark.asyncio
async def test_cross_run_matching_excludes_unevaluated_and_same_run(tmp_path):
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        yaml_text = 'name: alpha\ndirection: LONG\n'
        # S7: lookups only read runs sharing the evaluation context.
        for run in ('current', 'other', 'broken'):
            await storage.save_llm_run(LLMRunConfig(
                run_id=run, strategy_brief='x', date_from='2026-01-01', date_to='2026-01-10',
                max_iterations=1, indicator_filters={'modules': ['general']},
                catalog_snapshot={'allowed_catalog': {'general': []}}))
        async def save(run, iteration, outcome, content):
            return await storage.save_llm_iteration(
                run_id=run, iteration_number=iteration, strategy_yaml='', yaml_content=content,
                backtest_result={'outcome': outcome},
                fitness_result={'strategy_name': 'alpha', 'passes_filters': False},
            )
        await save('current', 1, 'pass', yaml_text)
        await save('other', 1, 'fail_backtest', yaml_text)
        assert await storage.find_cross_run_match('current', yaml_text) is None
        await save('broken', 1, 'fail_fitness', 'name: [')
        strategy_id = await save('other', 2, 'fail_fitness', yaml_text)
        match = await storage.find_cross_run_match('current', 'direction: LONG\nname: alpha\n')
        # Same context and same canonical YAML (key order ignored): exact duplicate.
        assert match == {'kind': 'duplicate', 'run_id': 'other', 'strategy_id': strategy_id}
        match = await storage.find_cross_run_match('current', 'name: beta\ndirection: LONG\n')
        assert match == {'kind': 'same_thesis', 'run_id': 'other', 'strategy_id': strategy_id}
    finally:
        await db.close()


@pytest.mark.asyncio
# The exact-duplicate case is covered realistically by
# test_second_run_with_identical_proposal_skips_backtest (a hand-built prior YAML
# would skip the loop's own normalization and not be an exact duplicate).
@pytest.mark.parametrize('kind', ['same_thesis', 'unique', 'lookup_error'])
async def test_loop_cross_run_behavior(tmp_path, kind):
    db = Database(str(tmp_path / 'loop.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        cfg = LLMRunConfig(run_id='current', strategy_brief='scalping', date_from='2026-01-01',
                           date_to='2026-01-10', max_iterations=1,
                           indicator_filters={'modules': ['general']},
                           catalog_snapshot={'allowed_catalog': {'general': []}})
        await storage.save_llm_run(cfg)
        proposed = {'name': 'alpha', 'direction': 'LONG', 'required_conditions': [],
                    'exit_config': {'tp1_close_pct': 100, 'max_hold_seconds': 14400, 'context_invalidation': False, 'stop_loss': {'type': 'pct_from_entry', 'value': 0.4}}}
        evaluated = _apply_position_size_override(proposed, cfg)
        prior = dict(evaluated)
        if kind == 'same_thesis':
            prior['name'] = 'other'
        if kind == 'unique':
            prior['direction'] = 'SHORT'
        await storage.save_llm_run(LLMRunConfig(
            run_id='prior', strategy_brief='scalping', date_from='2026-01-01', date_to='2026-01-10',
            max_iterations=1, indicator_filters={'modules': ['general']},
            catalog_snapshot={'allowed_catalog': {'general': []}}))  # same context (S7)
        strategy_id = await storage.save_llm_iteration(
            run_id='prior', iteration_number=1, strategy_yaml='', yaml_content=yaml.safe_dump(prior),
            backtest_result={'outcome': 'fail_fitness'},
            fitness_result={'strategy_name': 'prior', 'passes_filters': False})
        provider = MagicMock()
        provider.generate = AsyncMock(return_value=SimpleNamespace(
            content=yaml.safe_dump(proposed), reasoning='', latency_ms=1, finish_reason='',
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, estimated_cost_usd=0)))
        iterator = StrategyIterator(cfg, DesignerConfig(provider='stub', semantic_repair_attempts=0), storage, provider)
        iterator._parser.parse = MagicMock(return_value=SimpleNamespace(
            success=True, yaml_dict=proposed, yaml_content=yaml.safe_dump(proposed),
            yaml_raw=yaml.safe_dump(proposed), reasoning='', audit_blob=''))
        async def semantic(**kwargs):
            return kwargs['yaml_dict'], kwargs['result'], False
        iterator._run_semantic_validation_with_retry = semantic
        iterator._detect_fire_rate_antipatterns = MagicMock(return_value=[])
        if kind == 'lookup_error':
            storage.find_cross_run_match = AsyncMock(side_effect=RuntimeError('lookup unavailable'))
        iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], None, {
            'passes_filters': 0, 'fitness_score': 0, 'filter_failures': '[]'}))
        with patch('backend.generator.llm_designer.iterator.validate_strategy_dict_with_catalog', return_value=[]), \
             patch('backend.generator.llm_designer.iterator.validate_strategy_dict', return_value=[]), \
             patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), \
             patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
            summary = await iterator.run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        rows = await storage.get_run_iterations('current')
        assert len(rows) == 1
        if kind == 'duplicate':
            assert iterator._eval_via_nautilus_subprocess.await_count == 0
            assert rows[0]['rejection_layer'] == 'duplicate'
            assert rows[0]['rejection_details']['summary'] == f'duplicate of run prior strategy {strategy_id}'
            assert summary.failed_count == 0
            assert build_rejection_funnel(rows)['by_rejection_layer']['duplicate'] == 1
            request = iterator._prompt_builder.build_request(2, [], summary.iterations[0])
            assert 'duplicate of run prior' in request.messages[-1].content
        else:
            assert iterator._eval_via_nautilus_subprocess.await_count == 1
            assert rows[0]['outcome'] == 'fail_fitness'
            if kind == 'same_thesis':
                assert rows[0]['rejection_layer'] is None
                assert rows[0]['rejection_details'] is None
                assert rows[0]['cross_run_note'] == f'same thesis as run prior strategy {strategy_id}'
                request = iterator._prompt_builder.build_request(2, [], summary.iterations[0])
                assert 'same thesis as run prior' in request.messages[-1].content
            else:
                assert rows[0]['rejection_layer'] is None
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_second_run_with_identical_proposal_skips_backtest(tmp_path):
    """Realistic contract: what run A persists after its own normalization must be
    recognized by run B for the same LLM proposal (no hand-built prior YAML)."""
    db = Database(str(tmp_path / 'two_runs.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        proposed = {'name': 'alpha', 'direction': 'LONG', 'required_conditions': [],
                    'exit_config': {'tp1_close_pct': 100, 'max_hold_seconds': 14400, 'context_invalidation': False, 'stop_loss': {'type': 'pct_from_entry', 'value': 0.4}}}
        calls = []

        async def run_once(run_id):
            cfg = LLMRunConfig(run_id=run_id, strategy_brief='scalping', date_from='2026-01-01',
                               date_to='2026-01-10', max_iterations=1,
                               indicator_filters={'modules': ['general']},
                               catalog_snapshot={'allowed_catalog': {'general': []}})
            await storage.save_llm_run(cfg)
            provider = MagicMock()
            provider.generate = AsyncMock(return_value=SimpleNamespace(
                content=yaml.safe_dump(proposed), reasoning='', latency_ms=1, finish_reason='',
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, estimated_cost_usd=0)))
            it = StrategyIterator(cfg, DesignerConfig(provider='stub', semantic_repair_attempts=0), storage, provider)
            it._parser.parse = MagicMock(return_value=SimpleNamespace(
                success=True, yaml_dict=dict(proposed), yaml_content=yaml.safe_dump(proposed),
                yaml_raw=yaml.safe_dump(proposed), reasoning='', audit_blob=''))

            async def semantic(**kwargs):
                return kwargs['yaml_dict'], kwargs['result'], False
            it._run_semantic_validation_with_retry = semantic
            it._detect_fire_rate_antipatterns = MagicMock(return_value=[])

            async def evaluate(*a, **k):
                calls.append(run_id)
                return ({}, [], None, {'passes_filters': 0, 'fitness_score': 0, 'filter_failures': '[]'})
            it._eval_via_nautilus_subprocess = evaluate
            with patch('backend.generator.llm_designer.iterator.validate_strategy_dict_with_catalog', return_value=[]), \
                 patch('backend.generator.llm_designer.iterator.validate_strategy_dict', return_value=[]), \
                 patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), \
                 patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
                summary = await it.run(data_dir=str(tmp_path), output_dir=str(tmp_path))
            return await storage.get_run_iterations(run_id), it, summary

        first, _, _ = await run_once('run_a')
        second, it_b, summary_b = await run_once('run_b')
        assert calls == ['run_a']
        assert first[0]['outcome'] == 'fail_fitness'
        assert second[0]['rejection_layer'] == 'duplicate'
        assert second[0]['rejection_details']['summary'].startswith('duplicate of run run_a strategy ')
        assert summary_b.failed_count == 0
        run = await storage.get_run_detail('run_b')
        assert run['total_tested'] == 1
        assert run['config']['iteration_stats']['duplicate_count'] == 1
        assert build_rejection_funnel(second)['by_rejection_layer']['duplicate'] == 1
        request = it_b._prompt_builder.build_request(2, [], summary_b.iterations[0])
        assert 'duplicate of run run_a' in request.messages[-1].content
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_lookup_parses_each_stored_yaml_once_and_sees_edits(tmp_path, monkeypatch):
    """S10: repeated lookups must not re-parse unchanged history (measured ~1.5 ms/row),
    while an edited yaml_content is re-evaluated."""
    import backend.generator.screening_priority as sp
    db = Database(str(tmp_path / 'cache.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        cfg = dict(strategy_brief='test', date_from='2026-01-01', date_to='2026-01-10', indicator_filters={'modules': ['general']})
        await storage.save_llm_run(LLMRunConfig(run_id='prior', **cfg))
        await storage.save_llm_run(LLMRunConfig(run_id='current', **cfg))
        prior = {'name': 'p', 'direction': 'LONG', 'required_conditions': []}
        sid = await storage.save_llm_iteration(
            run_id='prior', iteration_number=1, strategy_yaml='', yaml_content=yaml.safe_dump(prior),
            backtest_result={'outcome': 'fail_fitness'},
            fitness_result={'strategy_name': 'p', 'passes_filters': False})
        calls = []
        real = sp.canonical_yaml_sha256
        monkeypatch.setattr(sp, 'canonical_yaml_sha256', lambda text: (calls.append(text), real(text))[1])
        probe = yaml.safe_dump({'name': 'q', 'direction': 'SHORT', 'required_conditions': []})
        assert await storage.find_cross_run_match('current', probe) is None
        first = len(calls)
        assert await storage.find_cross_run_match('current', probe) is None
        assert len(calls) - first == 1  # only the probe itself
        await db._conn.execute('UPDATE generator_strategies SET yaml_content=? WHERE id=?',
                               (probe, sid))
        await db._conn.commit()
        match = await storage.find_cross_run_match('current', probe)
        assert match == {'kind': 'duplicate', 'run_id': 'prior', 'strategy_id': sid}
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_concurrent_lookup_preserves_results_and_parses_off_loop(tmp_path, monkeypatch):
    """S10: concurrent lookups stay correct; stored rows are parsed off the event loop."""
    import asyncio
    import threading
    import aiosqlite
    import backend.generator.screening_priority as sp

    async with aiosqlite.connect(tmp_path / 'lookup.db') as conn:
        await conn.executescript("""
            CREATE TABLE generator_strategies(
                id INTEGER, run_id TEXT, yaml_content TEXT, iteration_number INTEGER);
            CREATE TABLE llm_iterations(run_id TEXT, iteration INTEGER, outcome TEXT);
        """)
        await conn.execute('CREATE TABLE generator_runs(run_id TEXT, config_json TEXT)')
        config = '{"date_from":"2026-01-01","date_to":"2026-01-10","initial_capital":1000,"leverage":1,"fitness_targets":{}}'
        await conn.executemany('INSERT INTO generator_runs VALUES (?,?)', [(name, config) for name in ('current', 'broken', 'earliest', 'exact')])
        rows = [(1, 'broken', 'name: [', None),
                (2, 'earliest', 'name: alpha\ndirection: LONG', None),
                (3, 'exact', 'name: beta\ndirection: LONG', None)]
        await conn.executemany('INSERT INTO generator_strategies VALUES (?,?,?,?)', rows)
        await conn.commit()
        storage = GeneratorStorage(SimpleNamespace(_conn=conn))
        probes = ['name: beta\ndirection: LONG', 'name: z\ndirection: LONG', 'name: z\ndirection: SHORT']
        expected = [{'kind': 'duplicate', 'run_id': 'exact', 'strategy_id': 3},
                    {'kind': 'same_thesis', 'run_id': 'earliest', 'strategy_id': 2}, None]
        calls = []
        real = sp.canonical_yaml_sha256
        main_thread = threading.get_ident()

        def traced(text):
            calls.append((text, threading.get_ident()))
            return real(text)

        monkeypatch.setattr(sp, 'canonical_yaml_sha256', traced)
        results = await asyncio.gather(*(storage.find_cross_run_match('current', t) for t in probes * 8))
        assert results == expected * 8
        stored_only = {rows[0][2], rows[1][2]}
        assert all(thread != main_thread for text, thread in calls if text in stored_only)
        calls.clear()
        assert await storage.find_cross_run_match('current', probes[0]) == expected[0]
        assert len(calls) == 1 and calls[0][0] == probes[0] and calls[0][1] != main_thread
        await conn.execute('UPDATE generator_strategies SET yaml_content=? WHERE id=3', (probes[2],))
        await conn.commit()
        assert await storage.find_cross_run_match('current', probes[2]) == expected[0]


@pytest.mark.asyncio
async def test_cold_cache_exact_match_returns_before_parsing_all_history(tmp_path, monkeypatch):
    """Review R4-001: an early exact duplicate must not wait for the whole history."""
    import aiosqlite
    import backend.generator.screening_priority as sp

    async with aiosqlite.connect(tmp_path / 'early.db') as conn:
        await conn.executescript("""
            CREATE TABLE generator_strategies(
                id INTEGER, run_id TEXT, yaml_content TEXT, iteration_number INTEGER);
            CREATE TABLE llm_iterations(run_id TEXT, iteration INTEGER, outcome TEXT);
        """)
        await conn.execute('CREATE TABLE generator_runs(run_id TEXT, config_json TEXT)')
        config = '{"date_from":"2026-01-01","date_to":"2026-01-10","initial_capital":1000,"leverage":1,"fitness_targets":{}}'
        await conn.executemany('INSERT INTO generator_runs VALUES (?,?)', [(name, config) for name in ('current', 'prior')])
        target = 'name: beta\ndirection: LONG'
        rows = [(1, 'prior', target, None)] + [
            (i, 'prior', f'name: s{i}\ndirection: SHORT\nx: {i}', None) for i in range(2, 2002)]
        await conn.executemany('INSERT INTO generator_strategies VALUES (?,?,?,?)', rows)
        await conn.commit()
        storage = GeneratorStorage(SimpleNamespace(_conn=conn))
        calls = []
        real = sp.canonical_yaml_sha256
        monkeypatch.setattr(sp, 'canonical_yaml_sha256', lambda text: (calls.append(text), real(text))[1])
        match = await storage.find_cross_run_match('current', target)
        assert match == {'kind': 'duplicate', 'run_id': 'prior', 'strategy_id': 1}
        assert len(calls) <= 501  # the probe plus at most one chunk


@pytest.mark.asyncio
async def test_unrelated_same_direction_strategy_is_not_same_thesis(tmp_path):
    """JD-B-001: direction alone must not make two strategies the same thesis."""
    from pathlib import Path
    import aiosqlite

    strategies = Path(__file__).resolve().parents[2] / 'signals' / 'strategies'
    prior = (strategies / 'absorption_fade_long.yaml').read_text(encoding='utf-8')
    probe = (strategies / 'momentum_long.yaml').read_text(encoding='utf-8')
    async with aiosqlite.connect(tmp_path / 'thesis.db') as conn:
        await conn.executescript("""
            CREATE TABLE generator_strategies(
                id INTEGER, run_id TEXT, yaml_content TEXT, iteration_number INTEGER);
            CREATE TABLE llm_iterations(run_id TEXT, iteration INTEGER, outcome TEXT);
        """)
        await conn.execute('CREATE TABLE generator_runs(run_id TEXT, config_json TEXT)')
        await conn.execute('INSERT INTO generator_strategies VALUES (1, ?, ?, NULL)', ('prior', prior))
        await conn.commit()
        storage = GeneratorStorage(SimpleNamespace(_conn=conn))
        assert await storage.find_cross_run_match('current', probe) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['equal', 'date_from', 'date_to', 'taker_fee', 'maker_fee', 'slippage_pct', 'initial_capital', 'leverage', 'fitness_targets', 'screening_gates', 'unreadable'])
async def test_duplicate_requires_matching_persisted_context(tmp_path, change):
    import json
    db = Database(str(tmp_path / 'context.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        base = dict(strategy_brief='test', date_from='2026-01-01', date_to='2026-01-10',
                    indicator_filters={'modules': ['general']}, fitness_targets={'min_pf': 1.2})
        await storage.save_llm_run(LLMRunConfig(run_id='prior', **base))
        await storage.save_llm_run(LLMRunConfig(run_id='current', **base))
        text = 'name: alpha\ndirection: LONG\nrequired_conditions: []\n'
        sid = await storage.save_llm_iteration(run_id='prior', iteration_number=1, strategy_yaml='', yaml_content=text,
                    backtest_result={'outcome': 'fail_fitness'}, fitness_result={'strategy_name': 'alpha', 'passes_filters': False})
        config = await storage.get_run_config_dict('prior')
        values = {'date_from': '2026-01-02', 'date_to': '2026-01-11', 'taker_fee': 0.0006,
                  'maker_fee': 0.0003, 'slippage_pct': 0.02, 'initial_capital': 2000, 'leverage': 2,
                  'fitness_targets': {'min_pf': 1.3}, 'screening_gates': {'min_trades': 2}}
        if change in values:
            config[change] = values[change]
        encoded = '{bad' if change == 'unreadable' else json.dumps(config)
        await db._conn.execute('UPDATE generator_runs SET config_json=? WHERE run_id=?', (encoded, 'prior'))
        await db._conn.commit()
        match = await storage.find_cross_run_match('current', text)
        # A different evaluation context is not read at all (S7): no duplicate and no thesis note.
        assert match == ({'kind': 'duplicate', 'run_id': 'prior', 'strategy_id': sid} if change == 'equal' else None)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_provider_early_break_persists_reconciled_counts_in_status(tmp_path, monkeypatch):
    from backend.api import generator_routes as routes
    from backend.generator.llm_designer.iterator import _DuplicateOutcome
    from backend.generator.llm_designer.models import IterationResult, IterationOutcome
    db = Database(str(tmp_path / 'early_stats.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        cfg = LLMRunConfig(run_id='stats', strategy_brief='test', date_from='2026-01-01', date_to='2026-01-10', max_iterations=5, indicator_filters={'modules': ['general']}, catalog_snapshot={'allowed_catalog': {'general': []}})
        await storage.save_llm_run(cfg)
        iterator = StrategyIterator(cfg, DesignerConfig(provider='stub'), storage, MagicMock())
        iterator._MAX_CONSECUTIVE_PROVIDER_ERRORS = 1
        async def iteration(iteration, **kwargs):
            outcome = _DuplicateOutcome.DUPLICATE if iteration == 1 else IterationOutcome.FAIL_PROVIDER
            await storage.save_rejected_strategy('stats', iteration, '', '', 'duplicate' if iteration == 1 else 'provider', 'test', outcome.value)
            return IterationResult(iteration=iteration, outcome=outcome, transient_provider_error=iteration == 2)
        iterator._run_iteration = iteration
        summary = await iterator.run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        detail = await storage.get_run_detail('stats')
        stats = detail['config']['iteration_stats']
        assert summary.total_iterations == detail['total_tested'] == 2
        assert detail['passed_count'] + detail['failed_count'] + stats['duplicate_count'] + stats['other_count'] == 2
        assert (detail['failed_count'], stats['duplicate_count']) == (1, 1)
        monkeypatch.setattr(routes, '_storage', storage)
        monkeypatch.setattr(routes, '_current_run_id', 'stats')
        monkeypatch.setattr(routes, '_current_process', SimpleNamespace(poll=lambda: 0))
        response = await routes.llm_run_status('stats')
        assert response['duplicate_count'] == 1
        assert response['failed_count'] == 1
        monkeypatch.setattr(routes, '_current_process', None)
        monkeypatch.setattr(routes, '_engine', SimpleNamespace(_current_run={'iteration': 2}, _current_iterator=None))
        response = await routes.llm_run_status('stats')
        assert response['duplicate_count'] == 1
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_lookup_evicts_and_hashes_rows_off_event_loop(tmp_path, monkeypatch):
    import threading
    import backend.generator.storage as storage_module
    import backend.generator.screening_priority as priority
    db = Database(str(tmp_path / 'bounded.db'))
    await db.connect()
    try:
        store = GeneratorStorage(db)
        await store.initialize()
        cfg = dict(strategy_brief='test', date_from='2026-01-01', date_to='2026-01-10', indicator_filters={'modules': ['general']})
        await store.save_llm_run(LLMRunConfig(run_id='prior', **cfg))
        await store.save_llm_run(LLMRunConfig(run_id='current', **cfg))
        texts = [f'name: item{i}\ndirection: LONG\n' for i in range(3)]
        for i, text in enumerate(texts):
            await store.save_llm_iteration(run_id='prior', iteration_number=i+1, strategy_yaml='', yaml_content=text,
                backtest_result={'outcome': 'fail_fitness'}, fitness_result={'strategy_name': str(i), 'passes_filters': False})
        monkeypatch.setattr(storage_module, 'CROSS_RUN_IDENTITY_CACHE_LIMIT', 2, raising=False)
        threads = []
        real_hash, real_parse = storage_module.hashlib.sha256, priority.canonical_yaml_sha256
        def traced_hash(value=b'', *args, **kwargs):
            if isinstance(value, bytes) and value.decode('utf-8', errors='ignore') in texts:
                threads.append(('hash', threading.get_ident()))
            return real_hash(value, *args, **kwargs)
        def traced_parse(value):
            if value in texts:
                threads.append(('parse', threading.get_ident()))
            return real_parse(value)
        monkeypatch.setattr(storage_module.hashlib, 'sha256', traced_hash)
        monkeypatch.setattr(priority, 'canonical_yaml_sha256', traced_parse)
        await store.find_cross_run_match('current', 'name: probe\ndirection: SHORT')
        assert len(store._cross_run_identity_cache) == 2
        assert {kind for kind, _ in threads} == {'hash', 'parse'}
        assert all(thread != threading.get_ident() for _, thread in threads)
        threads.clear()
        await store.find_cross_run_match('current', 'name: probe\ndirection: SHORT')
        assert any(kind == 'parse' for kind, _ in threads)
    finally:
        await db.close()
