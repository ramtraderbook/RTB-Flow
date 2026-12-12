from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig


def builder(modules, use_nautilus=False):
    catalog = {module: [{'name': name, 'module': module}] for module, name in modules.items()}
    run = LLMRunConfig(run_id='technical-diversity', archetype='momentum_continuation',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': list(catalog)})
    return PromptBuilder(run, DesignerConfig(), use_nautilus=use_nautilus)


def test_guidance_rotates_in_public_first_and_iterate_messages():
    subject = builder({'technical': 'rsi_5m', 'orderflow': 'delta_current_5m'})
    first = subject.build_request(1, []).messages[-1].content
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
    second = subject.build_request(2, [], last_result=result).messages[-1].content
    assert 'Diversidad técnica (exploración, no cuota)' in first
    assert 'R01, R02, R03, R06 y RA01' in first
    assert 'mono-trigger' in first
    assert 'familias obligatorias del arquetipo' in first
    assert 'Explorá otra familia técnica' in second
    assert 'Diversidad técnica (exploración, no cuota)' in second


def test_filtered_module_has_no_guidance():
    subject = builder({'technical': 'rsi_5m'})
    assert 'Diversidad técnica (exploración, no cuota)' not in subject.build_request(1, []).messages[-1].content


def test_real_cribado_catalog_guidance_serialized_and_deterministic():
    modules = {'technical': 'rsi_5m', 'orderflow': 'delta_current_5m'}
    def messages():
        subject = builder(modules, use_nautilus=True)
        subject._run.direction = 'LONG'
        result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
        return [subject.build_request(1, []).messages[-1].content,
                subject.build_request(2, [], last_result=result).messages[-1].content]
    first, second = messages()
    assert (first, second) == tuple(messages())
    for message in (first, second):
        assert '**technical**\n  - `rsi_5m`' in message
        assert '**orderflow**\n  - `delta_current_5m`' in message
        assert 'Diversidad técnica (exploración, no cuota)' in message
    assert 'Considerá condiciones REQUIRED' in first
    assert 'Explorá otra familia técnica' in second


def test_cribado_rejected_module_and_legacy_no_technical_have_no_guidance():
    for modules, nautilus in [({'technical': 'ema_4h_200', 'orderflow': 'delta_current_5m'}, True),
                              ({'orderflow': 'delta_current_5m'}, False),
                              ({'technical': 'rsi_5m'}, True)]:
        subject = builder(modules, use_nautilus=nautilus)
        subject._run.direction = 'LONG'
        result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
        for message in (subject.build_request(1, []).messages[-1].content,
                        subject.build_request(2, [], last_result=result).messages[-1].content):
            assert 'Diversidad técnica (exploración, no cuota)' not in message
