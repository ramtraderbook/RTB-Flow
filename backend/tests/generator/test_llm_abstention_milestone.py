"""The milestone cannot validate a generation stopped for abstention."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.generator.milestone_coordinator import MilestoneCoordinator
from backend.generator.models import LLMRunConfig
from backend.generator.request_assembler import assemble_strategy_request
from backend.generator.storage import GeneratorStorage
from backend.generator.strategy_intent import StrategyIntent
from backend.storage.database import Database


@pytest.mark.asyncio
async def test_abstention_terminates_without_shortlist():
    storage = AsyncMock()
    storage.get_milestone.side_effect = [
        {'state': 'GENERATING'},
        {'state': 'COMPLETED_NO_VALIDATED_CANDIDATE', 'terminal_reason': 'repeated_abstention'},
    ]
    storage.get_llm_run_config.return_value = SimpleNamespace(status='completed', stop_reason='repeated_abstention')
    result = await MilestoneCoordinator(storage, launcher=None, verifier=None).tick('run')
    storage.mark_milestone_exhausted.assert_awaited_once_with('run', 'repeated_abstention')
    storage.persist_shortlist.assert_not_awaited()
    assert result['state'] == 'COMPLETED_NO_VALIDATED_CANDIDATE'
    assert result['terminal_reason'] == 'repeated_abstention'


@pytest.mark.asyncio
async def test_terminal_state_is_durable(tmp_path):
    db = Database(str(tmp_path / 'milestone.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = LLMRunConfig(run_id='abstention_milestone', source='web', strategy_brief='Order flow',
                           direction='LONG', trigger_timeframes=['5m'], context_timeframes=['1h'],
                           backtest_mode='precise', date_from='2026-01-01', date_to='2026-01-03',
                           max_iterations=4, initial_capital=1000, leverage=2,
                           slippage_pct=0.01, taker_fee=0.00055, maker_fee=0.0002,
                           indicator_filters={'modules': ['orderflow']})
        intent = StrategyIntent.seal(assemble_strategy_request(run_id=run.run_id,
                                     strategy_brief=run.strategy_brief, run_config=run))
        await storage.admit_screening_milestone(run, intent, {'designer': {}})
        await storage.mark_run_completed(run.run_id, 'completed', stop_reason='repeated_abstention')
        result = await MilestoneCoordinator(storage, launcher=None, verifier=None).tick(run.run_id)
        assert result['state'] == 'COMPLETED_NO_VALIDATED_CANDIDATE'
        assert result['terminal_reason'] == 'repeated_abstention'
        assert (await storage.get_milestone(run.run_id))['terminal_reason'] == 'repeated_abstention'
    finally:
        await db.close()
