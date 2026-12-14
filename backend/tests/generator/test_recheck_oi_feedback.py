import os
import pytest

os.environ.setdefault('BINANCE_API_KEY', 'test')
os.environ.setdefault('BINANCE_API_SECRET', 'test')

from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.signals.semantic_validator import SemanticIssue
from backend.tests.generator.test_strategy_brief_entrypoints import make_run


@pytest.mark.parametrize('name', ['oi_trend_1h', 'bar_stats_4h_avg_oi_change'])
def test_oi_excluded_keys_stay_out_of_generated_rejection_feedback(name):
    run = make_run()
    run.catalog_snapshot['excluded_families'] = {'oi': {'reason': 'Excluida por el operador'}}
    builder = PromptBuilder(run, DesignerConfig(provider='test'))
    iterator = StrategyIterator.__new__(StrategyIterator)
    iterator._run = run
    errors = iterator._validate_strategy({'required_conditions': [{'indicator': name}]})
    assert len(errors) == 1 and 'familia oi excluida' in errors[0]
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE,
                             filter_failures=errors,
                             error_msg='Previous YAML was rejected by validator:\n1. ' + errors[0])
    message = builder.build_request(2, [], last_result=result).get_user_text()
    assert 'Corregí el YAML y reemitilo.' in message
    assert name not in message


def test_oi_excluded_keys_stay_out_of_semantic_issue_text():
    run = make_run()
    run.catalog_snapshot['excluded_families'] = {'oi': {'reason': 'Excluida por el operador'}}
    builder = PromptBuilder(run, DesignerConfig(provider='test'))
    name = 'bar_stats_4h_avg_oi_change'
    issue = SemanticIssue(rule_id='R06', message=f"required: '{name}' tiene role_hint=context. Usá VWAP para confirmar.",
                          offending_indicators=[name])
    message = builder.build_semantic_retry_request([issue], [], 1).get_user_text()
    assert 'Usá VWAP para confirmar.' in message
    assert name not in message
    assert "required: 'indicador de OI excluido' tiene role_hint=context. Usá VWAP para confirmar." in message


def test_feedback_redaction_preserves_other_text_and_allowed_feedback():
    run = make_run()
    run.catalog_snapshot['excluded_families'] = {'oi': {'reason': 'Excluida por el operador'}}
    builder = PromptBuilder(run, DesignerConfig(provider='test'))
    feedback = 'oi_trend_1h, bar_stats_4h_avg_oi_change; vwap_1h y oi_trend_1h.'
    assert builder._redact_excluded_oi_feedback(feedback) == (
        'indicador de OI excluido, indicador de OI excluido; vwap_1h y indicador de OI excluido.'
    )
    run.catalog_snapshot['excluded_families'] = {}
    assert builder._redact_excluded_oi_feedback(feedback) == feedback
