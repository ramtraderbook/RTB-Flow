from dataclasses import replace
from pathlib import Path

import pytest

from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig


@pytest.mark.parametrize('v2', [False, True])
@pytest.mark.parametrize('brief', ['', '¿Rechaza el precio el VWAP semanal?'])
def test_shared_hypothesis_guidance_in_public_requests(v2, brief):
    catalog = {'orderflow': [{'name': 'delta_current_5m', 'module': 'orderflow'}]}
    run = LLMRunConfig(run_id='quality', strategy_brief=brief, date_from='2026-03-01', date_to='2026-03-12',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['orderflow']})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=v2)
    builder = PromptBuilder(run, config, use_nautilus=False)
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
    for request in (builder.build_request(1, []), builder.build_request(2, [], last_result=last)):
        prompt = request.messages[-1].content
        for phrase in ('pregunta explícita', 'mecanismos distintos y falsables',
                       'condiciones alcanzables', 'confirmación independiente',
                       'expectativa neta positiva después de costos', 'sin sustituir silenciosamente'):
            assert phrase in prompt
        if brief:
            assert brief in prompt


@pytest.mark.parametrize('brief', ['', '¿Funciona sweep como disparador?'])
def test_iteration_output_contract_and_low_activity_respect_thesis(brief):
    catalog = {'orderflow': [{'name': 'delta_current_5m', 'module': 'orderflow'}]}
    run = LLMRunConfig(run_id='iteration-contract', strategy_brief=brief,
                       date_from='2026-03-01', date_to='2026-03-12',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['orderflow']})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=True)
    builder = PromptBuilder(run, config, use_nautilus=False)
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS,
                           backtest_metrics={'total_trades': 0, 'profit_factor': 0})
    prompt = builder.build_request(2, [], last_result=last, previous_results=[last]).get_user_text()
    assert prompt.splitlines()[-1].lower() == 'solo yaml válido, sin cercos markdown ni explicación fuera del yaml.'
    assert 'Siguiente (preservá la pregunta explícita):' not in prompt
    assert 'misma pregunta explícita del operador' in prompt
    assert 'Si hay tesis, preservala:' not in prompt
    assert 'si no es parte de la tesis' in prompt.lower()
    assert 'faster-triggering anchors' in prompt
    assert 'if consistent with the thesis' in prompt.lower()
    assert 'Cribado aproximado (salidas al cierre 5m; no demuestra rentabilidad)' in prompt
    if brief:
        assert brief in prompt


@pytest.mark.parametrize('v2', [False, True])
def test_open_intent_with_previous_audit_and_novelty_explores_freely(v2):
    brief = 'Explorá libremente estrategias intradía.'
    catalog = {'orderflow': [{'name': 'delta_current_5m', 'module': 'orderflow'}]}
    run = LLMRunConfig(run_id='open-feedback', strategy_brief=brief,
                       date_from='2026-03-01', date_to='2026-03-12',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['orderflow']})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=v2)
    builder = PromptBuilder(run, config, use_nautilus=False)
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE,
                           audit_blob='{"hypothesis": "Reversión anterior", "main_risk": "ruido"}')
    last._novelty_warning = 'Advertencia: idea similar a la iteración 1 (similitud 0.80); proponé una tesis distinta.'
    prompt = builder.build_request(2, [], last_result=last).get_user_text()
    assert brief in prompt
    assert 'no confiable' in prompt.lower()
    assert 'Hypothesis: Reversión anterior' in prompt
    assert 'Main risk: ruido' in prompt
    assert last._novelty_warning in prompt
    assert 'Si es abierta, explorá mecanismos distintos y falsables' in prompt
    assert 'misma pregunta explícita del operador' in prompt
    assert 'Si hay tesis, preservala:' not in prompt


@pytest.mark.parametrize('v2', [False, True])
@pytest.mark.parametrize('outcome', [IterationOutcome.PASS, IterationOutcome.FAIL_FITNESS])
def test_rotated_archetype_and_required_slots_in_subsequent_request(v2, outcome):
    from backend.generator.llm_designer.archetypes import get_archetype

    catalog = {'orderflow': [{'name': 'delta_current_5m', 'module': 'orderflow'}],
               'technical': [{'name': 'rsi_5m', 'module': 'technical'}]}
    run = LLMRunConfig(run_id='rotation', direction='LONG', date_from='2026-03-01', date_to='2026-03-12',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': list(catalog)})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=v2)
    builder = PromptBuilder(run, config, use_nautilus=False)
    first = builder.current_archetype
    last = IterationResult(iteration=1, outcome=outcome)
    prompt = builder.build_request(2, [], last_result=last).get_user_text()
    assert builder.current_archetype != first
    assert f'Arquetipo activo: {builder.current_archetype}' in prompt
    for slot in get_archetype(builder.current_archetype).required_families:
        if slot.min_count:
            assert slot.family in prompt
            for horizon in slot.horizons:
                assert horizon in prompt


@pytest.mark.parametrize(('template', 'maximum'), [
    ('user_prompt_first.txt', 3766), ('user_prompt_iterate.txt', 696),
])
def test_static_prompt_budget(template, maximum):
    path = Path('backend/generator/llm_designer/templates') / template
    assert len(path.read_text(encoding='utf-8')) <= maximum


@pytest.mark.parametrize('v2', [False, True])
def test_financial_novelty_and_stall_feedback_preserves_untrusted_question(v2):
    brief = '¿Rechaza el precio el VWAP semanal?'
    catalog = {'orderflow': [{'name': 'delta_current_5m', 'module': 'orderflow'}]}
    run = LLMRunConfig(run_id='feedback', strategy_brief=brief, date_from='2026-03-01', date_to='2026-03-12',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['orderflow']})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=v2)
    builder = PromptBuilder(run, config, use_nautilus=False)
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS,
                           filter_failures=['screening_financial_prefilter: profit_factor'],
                           backtest_metrics={'profit_factor': 0.7, 'total_trades': 20})
    last._novelty_warning = 'Advertencia: idea similar a la iteración 1 (similitud 0.80); proponé una tesis distinta.'
    prompt = builder.build_request(2, [], last_result=last,
        stall_signal={'family': 'flow', 'count': 3, 'best_fitness': 0.2, 'iters': [1, 2, 3]}).messages[-1].content
    assert brief in prompt
    assert 'no confiable' in prompt.lower()
    assert '0.70' in prompt
    assert last._novelty_warning in prompt
    assert 'ESTANCAMIENTO DETECTADO' in prompt
    assert 'misma pregunta explícita' in prompt
