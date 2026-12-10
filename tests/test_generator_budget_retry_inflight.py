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
