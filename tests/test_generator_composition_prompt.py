from dataclasses import replace

import pytest

from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig


@pytest.mark.parametrize('milestone', [False, True])
@pytest.mark.parametrize('iteration', [1, 2])
def test_composition_prompt_and_unchanged_request(milestone, iteration):
    catalog = {'technical': [{'name': 'rsi_5m', 'module': 'technical'}],
               'orderflow': [{'name': 'delta_5m', 'module': 'orderflow'}]}
    run = LLMRunConfig(run_id='composition-prompt', direction='LONG', strategy_brief='brief de prueba',
                       date_from='2026-03-01', date_to='2026-03-24',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': list(catalog)})
    if milestone:
        run.design_window = {'date_from': run.date_from, 'date_to': run.date_to}
        run.holdout_window = {'date_from': '2026-03-25', 'date_to': '2026-03-31'}
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=milestone)
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE)
    def request():
        builder = PromptBuilder(run, config, use_nautilus=True)
        return builder.build_request(iteration, [], **({'last_result': last} if iteration == 2 else {}))
    baseline = request()
    run.composition = {'required_modules': ['technical', 'orderflow'],
                       'required_indicator_patterns': ['rsi_*'],
                       'forbidden_indicator_patterns': ['vwap_*']}
    changed = request()
    text = changed.messages[-1].content
    block = ('## Composición obligatoria del operador\n'
             'Módulos obligatorios: technical, orderflow\n'
             'Patrones obligatorios: rsi_*\n'
             'Patrones prohibidos: vwap_*\n'
             'un opcional sólo cuenta si min_required obliga a usarlo\n\n')
    assert block in text
    assert text.replace(block, '', 1) == baseline.messages[-1].content
    assert changed.system_prompt == baseline.system_prompt
    assert changed.messages[:-1] == baseline.messages[:-1]
    assert text.index(block) > text.index('brief de prueba')
    run.composition = None
    assert request() == baseline
