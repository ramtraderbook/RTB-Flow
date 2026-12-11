import pytest
from backend.api.generator_routes import LLMRunConfigBody, LLMRunBody, _build_llm_run_config
from backend.generator.request_assembler import assemble_strategy_request
from backend.generator.strategy_intent import StrategyIntent
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


def test_exit_defaults_and_explicit_operator_constraints():
    expected = {
        'sl_range': [0.3, 1.5], 'tp1_range': [2.0, 3.5],
        'tp2_range': [3.0, 5.0], 'trailing_types': ['breakeven'],
        'max_hold_range': [7200, 28800], 'tp1_close_range': [100.0, 100.0],
        'exit_on_exhaustion': 'deny', 'context_invalidation': 'deny',
    }
    assert LLMRunConfigBody().exit_constraints == expected
    explicit = {'sl_range': [0.3, 0.8]}
    assert LLMRunConfigBody(exit_constraints=explicit).exit_constraints == explicit


@pytest.mark.asyncio
async def test_omitted_exit_retry_matches_prechange_admission(tmp_path):
    db = Database(str(tmp_path / 'admission.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        body = LLMRunBody(strategy_brief='test', run_config={'date_from': '2026-01-01', 'date_to': '2026-02-01'})
        old = _build_llm_run_config(body, 'old')
        old.exit_constraints = {'sl_range': [0.3, 1.5], 'tp1_range': [2.0, 3.5],
            'tp2_range': [3.0, 5.0], 'trailing_types': ['breakeven'],
            'max_hold_range': [7200, 28800], 'tp1_close_range': [100.0, 100.0],
            'exit_on_exhaustion': 'deny', 'context_invalidation': 'deny'}
        intent = StrategyIntent.seal(assemble_strategy_request(run_id=old.run_id, strategy_brief=old.strategy_brief, run_config=old))
        first = await storage.admit_request_aware_llm_run(old, intent, {'designer': {}})
        retry = _build_llm_run_config(body, 'retry')
        second = await storage.admit_request_aware_llm_run(retry, intent, {'designer': {}})
        assert first[2] is True
        assert second == (first[0], first[1], False)
    finally:
        await db.close()
