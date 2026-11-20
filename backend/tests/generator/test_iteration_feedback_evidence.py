from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig


def builder():
    return PromptBuilder(LLMRunConfig(run_id='test', direction='LONG', catalog_snapshot={'allowed_catalog': {'general': []}}), DesignerConfig())


def test_pass_feedback_is_screening_not_approval():
    result = IterationResult(iteration=1, outcome=IterationOutcome.PASS, passed=True, strategy_name='x')
    text = builder()._build_iterate_user_prompt(2, result)
    assert 'APROBADA' not in text and 'pasó todos los filtros' not in text
    assert all(word in text for word in ('Cribado', 'aproximad', 'Replay', '5m', 'NUEVA'))


def test_financial_rejection_keeps_failures():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS, filter_failures=['PF low', 'WR low'])
    text = builder()._build_iterate_user_prompt(2, result)
    assert all(word in text for word in ('prefiltro', 'Cribado', 'PF low', 'WR low'))


def test_validation_feedback_preserved():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE, error_msg='bad yaml')
    assert '❌ YAML inválido' in builder()._build_iterate_user_prompt(2, result)
