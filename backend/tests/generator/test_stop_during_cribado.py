"""An operator stop during the Cribado subprocess wait (exploration ON) closes the iteration cleanly."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig, StopReason
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


async def _run(tmp_path, enabled, *, max_iterations=5, budget=10, external=False, critic=False):
    db = Database(str(tmp_path / 'stop.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = LLMRunConfig(run_id='run', strategy_brief='scalp', date_from='2026-01-01', date_to='2026-01-10',
                           max_iterations=max_iterations, indicator_filters={'modules': ['general']},
                           catalog_snapshot={'allowed_catalog': {'general': []}})
        await storage.save_llm_run(run)
        cfg = DesignerConfig(provider='stub', semantic_repair_attempts=0, target_passed=99, patience=99,
                             max_failures=1, max_budget_usd=budget,
                             features=GeneratorFeatures(exploration_progress_v1=enabled,
                                                        hypothesis_critic_v1=critic))
        provider = MagicMock()

        async def generate(request):
            strategy = {'name': 'strategy_1', 'direction': 'LONG',
                        'required_conditions': [{'module': 'general', 'indicator': 'indicator_1',
                                                 'operator': '>', 'value': 1}],
                        'exit_config': {'tp1_close_pct': 100, 'max_hold_seconds': 14400, 'context_invalidation': False, 'stop_loss': {'type': 'pct_from_entry', 'value': 0.4}}}
            return SimpleNamespace(content=yaml.safe_dump(strategy), reasoning='', latency_ms=1, finish_reason='',
                                   usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5,
                                                         estimated_cost_usd=0.07))
        provider.generate = generate
        iterator = StrategyIterator(run, cfg, storage, provider)
        iterator._persist_winner_to_memory = MagicMock()
        iterator._persist_nearmiss_to_memory = MagicMock()

        async def semantic(**kwargs):
            return kwargs['yaml_dict'], kwargs['result'], False
        iterator._run_semantic_validation_with_retry = semantic
        iterator._detect_fire_rate_antipatterns = MagicMock(return_value=[])

        async def evaluate(**kwargs):
            # The web stop arrives while the subprocess is running.
            iterator.stop()
            if external or not enabled:
                raise asyncio.CancelledError('external task cancellation')
            # Production wait returns the private signal only after child reaping.
            from backend.generator.llm_designer.iterator import _CribadoStopped
            raise _CribadoStopped()
        iterator._eval_via_nautilus_subprocess = AsyncMock(side_effect=evaluate)
        # Bind the exact bytes evaluated (provider text was dumped with different ordering).
        async def critic_check(result, yaml_dict, iteration):
            import hashlib
            result._critic_issues = []
            result._critic_yaml_binding = {'schema_version': 1, 'inspected_sha256':
                hashlib.sha256(result.yaml_content.encode('utf-8')).hexdigest()}
            return False
        if critic:
            iterator._apply_hypothesis_critic = critic_check
        with patch('backend.generator.llm_designer.iterator.validate_strategy_dict_with_catalog', return_value=[]), \
             patch('backend.generator.llm_designer.iterator.validate_strategy_dict', return_value=[]), \
             patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), \
             patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
            summary = await iterator.run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        rows = await storage.get_run_iterations('run')
        assert (await storage.get_run_detail('run'))['strategies'] == []
        return summary, rows, iterator._eval_via_nautilus_subprocess
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('max_iterations,budget', [(5, 10), (1, 10), (5, 0.01)])
async def test_stop_during_cribado_closes_iteration_with_known_cost(tmp_path, max_iterations, budget):
    summary, rows, evaluate = await _run(tmp_path, enabled=True, max_iterations=max_iterations, budget=budget)
    assert summary.stop_reason == StopReason.STOPPED
    assert evaluate.await_count == 1  # no further evaluation after the stop
    (row,) = rows
    assert row['outcome'] == 'skipped' and row['rejection_layer'] == 'stopped'
    assert row['strategy_id'] is None
    assert summary.failed_count == 0
    from backend.generator.llm_designer.exploration_checkpoint import restore_streaks, restore_totals
    previous = {**row, 'iteration': 1, 'outcome': 'fail_parse'}
    stopped = {**row, 'iteration': 2}
    assert restore_streaks('run', [previous, stopped]) == (1, 0)
    assert restore_totals('run', [row])['failed'] == 0
    assert row['cost_usd'] == pytest.approx(0.07)
    assert summary.total_cost_usd == pytest.approx(0.07)
    assert (row['tokens_in'], row['tokens_out'], row['latency_ms']) == (10, 5, 1)
    assert summary.total_prompt_tokens == 10 and summary.total_completion_tokens == 5


@pytest.mark.asyncio
async def test_stop_during_cribado_flag_off_keeps_previous_behavior(tmp_path):
    with pytest.raises(asyncio.CancelledError):
        await _run(tmp_path, enabled=False)


@pytest.mark.asyncio
async def test_external_cancellation_with_stop_flag_is_not_swallowed(tmp_path):
    with pytest.raises(asyncio.CancelledError, match='external task cancellation'):
        await _run(tmp_path, enabled=True, external=True)


@pytest.mark.asyncio
async def test_stopped_row_preserves_exact_critic_yaml_binding(tmp_path):
    import hashlib
    import json
    _, rows, _ = await _run(tmp_path, enabled=True, critic=True)
    (row,) = rows
    binding = json.loads(row['llm_audit_json'])['critic_yaml_binding']
    assert binding['status'] == 'verified'
    assert binding['inspected_sha256'] == binding['persisted_sha256']
    assert binding['persisted_sha256'] == hashlib.sha256(row['yaml_content'].encode('utf-8')).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize('external', [False, True])
async def test_real_child_is_reaped_before_stop_or_cancel_returns(external, tmp_path):
    import subprocess
    import sys
    from backend.generator.llm_designer.cribado_control import CribadoStopped, wait_for_cribado
    proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], cwd=tmp_path,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    flag = asyncio.Event()
    try:
        task = asyncio.create_task(wait_for_cribado(proc, flag))
        await asyncio.sleep(0)  # task entered its actual wait
        flag.set()
        if external:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if external else CribadoStopped):
            await task
        assert proc.poll() is not None
        assert proc.wait(timeout=0) == proc.returncode
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)


@pytest.mark.asyncio
async def test_terminate_timeout_escalates_to_kill():
    import subprocess
    from backend.generator.llm_designer.cribado_control import CribadoStopped, wait_for_cribado
    proc = MagicMock()
    proc.poll.return_value = None
    proc.wait.side_effect = [subprocess.TimeoutExpired('fake', 5), -9]
    flag = asyncio.Event()
    flag.set()
    with pytest.raises(CribadoStopped):
        await wait_for_cribado(proc, flag)
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()
    assert proc.wait.call_count == 2


@pytest.mark.asyncio
async def test_unconfirmed_child_exit_never_reports_cooperative_stop():
    from backend.generator.llm_designer.cribado_control import wait_for_cribado
    proc = MagicMock()
    proc.poll.return_value = None
    proc.terminate.side_effect = OSError('termination failed')
    flag = asyncio.Event()
    flag.set()
    with pytest.raises(OSError, match='termination failed'):
        await wait_for_cribado(proc, flag)
