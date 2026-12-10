"""Budget recovery after a worker fails with an in-flight Cribado row."""
from unittest.mock import AsyncMock, patch

import pytest

from backend.generator.storage import GeneratorStorage
from backend.generator.llm_designer.exploration_checkpoint import include_inflight_totals, restore_totals
from backend.storage.database import Database
from backend.llm.base import LLMUsage
from backend.llm.retry import retry_llm, current_budget_guard
from test_generator_rejection_loop import _prepare, _response, _run
from test_llm_nautilus_dispatch import _make_iterator


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['planner', 'critic'])
async def test_checkpoint_failure_stops_billed_planner_and_critic(tmp_path, phase):
    from backend.generator.llm_designer.hypothesis_planner import HypothesisPlanner
    from backend.generator.llm_designer.iterator import BudgetCheckpointError
    from backend.generator.llm_designer.models import IterationOutcome, IterationResult
    from backend.llm.budget_guard import BudgetGuard
    from backend.llm.retry import budget_settlement_observer

    db = Database(str(tmp_path / 'checkpoint.db'))
    await db.connect()
    try:
        await db._conn.execute('CREATE TABLE checkpoint (cost REAL)')
        await db._conn.execute("CREATE TRIGGER reject_checkpoint BEFORE INSERT ON checkpoint BEGIN SELECT RAISE(FAIL, 'checkpoint failed'); END")
        calls = []
        @retry_llm(guard=BudgetGuard(10, lambda: 0), worst_case=lambda *a, **k: 1)
        async def generate(request):
            calls.append(request)
            response = _response()
            response.usage = LLMUsage.from_counts(10, 5, 0.6)
            return response
        async def settle(amount, usage):
            try:
                await db._conn.execute('INSERT INTO checkpoint VALUES (?)', (amount,))
            except Exception as exc:
                raise BudgetCheckpointError('budget checkpoint failed') from exc
        token = budget_settlement_observer.set(settle)
        try:
            if phase == 'planner':
                planner = HypothesisPlanner(None)
                planner.generate_request = lambda request, cost: generate(request)
                with pytest.raises(BudgetCheckpointError, match='checkpoint'):
                    await planner.plan_brief({'direction': 'LONG', 'archetypes': []}, None, {}, [])
            else:
                iterator = _make_iterator(use_nautilus=True)
                iterator._cfg.provider = 'openai'
                iterator._provider.generate = generate
                result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
                result._critic_issues = []
                with patch('backend.generator.nautilus_indicator_gate.find_unsupported_nautilus_indicators', return_value=[]):
                    with pytest.raises(BudgetCheckpointError, match='checkpoint'):
                        await iterator._apply_llm_critic(result, None, {}, 1)
            assert len(calls) == 1
            async with db._conn.execute('SELECT COUNT(*) FROM checkpoint') as cursor:
                assert (await cursor.fetchone())[0] == 0
        finally:
            budget_settlement_observer.reset(token)
    finally:
        await db.close()


def test_deep_yaml_is_a_parse_failure():
    from backend.generator.llm_designer.response_parser import ResponseParser
    result = ResponseParser().parse('name: probe\nnested: ' + '[' * 2000 + '0' + ']' * 2000)
    assert not result.success
    assert result.error


@pytest.mark.asyncio
async def test_retry_restores_settlement_before_parsing(tmp_path, monkeypatch):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    db = Database(str(tmp_path / 'settlement.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        first = _make_iterator(use_nautilus=True)
        _prepare(first, storage, 3, False)
        first._cfg.max_budget_usd = 1.0
        response = _response()
        response.usage = LLMUsage.from_counts(10, 5, 0.6)
        calls = []
        @retry_llm()
        async def generate(request):
            calls.append(current_budget_guard.get()[0]._accounted_usd())
            return response
        first._provider.generate = generate
        async def crash(run_id, iteration, phase, message):
            if phase == 'parsing':
                raise RuntimeError('crash before parsing')
        first._emit_activity = crash
        await storage.save_llm_run(first._run)
        with patch('backend.generator.llm_designer.iterator._request_attempt_cost', return_value=0.5):
            with pytest.raises(RuntimeError, match='crash before parsing'):
                await _run(first)
            rows = await storage.get_run_iterations(first._run.run_id)
            assert rows[0]['cost_usd'] == pytest.approx(0.6)
            retry = _make_iterator(use_nautilus=True)
            _prepare(retry, storage, 3, False)
            retry._run.run_id = first._run.run_id
            retry._cfg.max_budget_usd = 1.0
            retry._provider.generate = generate
            summary = await _run(retry)
        assert calls == [0.0]
        assert summary.total_cost_usd == pytest.approx(0.6)
        assert summary.stop_reason.value == 'budget_reservation_exhausted'
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_first_call_refusal_has_consistent_iteration_summary(tmp_path, monkeypatch):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    db = Database(str(tmp_path / 'refusal.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 3, False)
        iterator._cfg.max_budget_usd = 1.0
        iterator._persist_iteration = iterator.__class__._persist_iteration.__get__(iterator)
        @retry_llm()
        async def generate(request):
            raise AssertionError('reservation should refuse before call')
        iterator._provider.generate = generate
        await storage.save_llm_run(iterator._run)
        with patch('backend.generator.llm_designer.iterator._request_attempt_cost', return_value=2.0):
            summary = await _run(iterator)
        rows = await storage.get_run_iterations(iterator._run.run_id)
        assert summary.stop_reason.value == 'budget_reservation_exhausted'
        assert summary.total_cost_usd == 0
        assert summary.total_iterations == len(summary.iterations) == len(rows)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_failed_settlement_checkpoint_aborts_before_parsing(tmp_path, monkeypatch):
    from unittest.mock import Mock
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    db = Database(str(tmp_path / 'failed-checkpoint.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 3, False)
        iterator._cfg.max_budget_usd = 1.0
        response = _response()
        response.usage = LLMUsage.from_counts(10, 5, 0.6)
        @retry_llm()
        async def generate(request):
            return response
        iterator._provider.generate = generate
        iterator._parser.parse = Mock()
        await storage.save_llm_run(iterator._run)
        await db._conn.execute("CREATE TRIGGER reject_checkpoint BEFORE INSERT ON llm_iterations "
                               "WHEN NEW.outcome = 'backtesting' BEGIN SELECT RAISE(FAIL, 'checkpoint failed'); END")
        with patch('backend.generator.llm_designer.iterator._request_attempt_cost', return_value=0.5):
            with pytest.raises(Exception, match='checkpoint'):
                await _run(iterator)
        iterator._parser.parse.assert_not_called()
        assert iterator._total_cost == pytest.approx(0.6)
        async with db._conn.execute('SELECT status, stop_reason FROM generator_runs WHERE run_id = ?',
                                    (iterator._run.run_id,)) as cursor:
            row = await cursor.fetchone()
        assert tuple(row) == ('failed', 'error')
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_retry_restores_ambiguous_failed_attempt(tmp_path, monkeypatch):
    import asyncio
    from backend.llm.exceptions import LLMTimeoutError
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    db = Database(str(tmp_path / 'timeout.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        first = _make_iterator(use_nautilus=True)
        _prepare(first, storage, 3, False)
        first._cfg.max_budget_usd = 1.0
        @retry_llm()
        async def generate(request):
            raise LLMTimeoutError('ambiguous')
        first._provider.generate = generate
        await storage.save_llm_run(first._run)
        with patch('backend.generator.llm_designer.iterator._request_attempt_cost', return_value=0.6), \
             patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock, side_effect=asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await _run(first)
        rows = await storage.get_run_iterations(first._run.run_id)
        assert rows[0]['cost_usd'] == pytest.approx(0.6)
        totals = include_inflight_totals(first._run.run_id, rows, restore_totals(first._run.run_id, rows))
        assert totals['cost_usd'] == pytest.approx(0.6)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_retry_restores_charged_provisional_iteration(tmp_path, monkeypatch):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    db = Database(str(tmp_path / 'inflight.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        first = _make_iterator(use_nautilus=True)
        _prepare(first, storage, 3, False)
        first._cfg.max_budget_usd = 1.0
        response = _response()
        response.usage = LLMUsage.from_counts(10, 5, 0.6)
        calls = []

        @retry_llm()
        async def generate(request):
            calls.append(current_budget_guard.get()[0]._accounted_usd())
            return response

        first._provider.generate = generate
        first._eval_via_nautilus_subprocess = AsyncMock(side_effect=RuntimeError('cribado failed'))
        await storage.save_llm_run(first._run)
        with patch('backend.generator.llm_designer.iterator._request_attempt_cost', return_value=0.5):
            with pytest.raises(RuntimeError, match='cribado failed'):
                await _run(first)
            rows = await storage.get_run_iterations(first._run.run_id)
            assert rows[0]['outcome'] == 'backtesting'
            assert rows[0]['cost_usd'] == pytest.approx(0.6)
            assert rows[0]['tokens_in'] == 10
            assert rows[0]['tokens_out'] == 5
            retry = _make_iterator(use_nautilus=True)
            _prepare(retry, storage, 3, False)
            retry._run.run_id = first._run.run_id
            retry._cfg.max_budget_usd = 1.0
            retry._provider.generate = generate
            summary = await _run(retry)
        assert calls == [0.0]
        assert summary.total_cost_usd == pytest.approx(0.6)
        assert summary.stop_reason.value == 'budget_reservation_exhausted'
        # A terminal replacement (or a duplicate join row) is never charged twice.
        provisional = rows[0]
        await storage.save_rejected_strategy(first._run.run_id, 1, 'done', 'yaml',
                                             'parse', 'failed', 'fail_parse', cost_usd=0.6)
        terminal_rows = await storage.get_run_iterations(first._run.run_id)
        combined = terminal_rows + [provisional, provisional]
        totals = include_inflight_totals(first._run.run_id, combined,
                                         restore_totals(first._run.run_id, combined))
        assert totals['cost_usd'] == pytest.approx(0.6)
    finally:
        await db.close()
