from dataclasses import replace
from types import SimpleNamespace

from backend.generator.llm_designer.diversity import choose_niche, compare_ideas, complexity_errors
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig


def _strategy(names, optional=()):
    return {'required_conditions': [{'indicator': name} for name in names],
            'optional_conditions': {'conditions': [{'indicator': name} for name in optional]}}


def test_coverage_warning_preserves_system_prompt_identity():
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=True)
    run = LLMRunConfig(run_id='feed', date_from='2026-03-01', date_to='2026-03-12', catalog_snapshot={
        'allowed_catalog': {'general': [{'name': 'delta_5m', 'module': 'general'}]},
        'allowed_modules': ['general'], 'excluded_families': {'oi': {}, 'liquidations': {}}})
    builder = PromptBuilder(run, config, use_nautilus=False)
    identity = builder.system_prompt_identity()
    prompt = builder.build_request(1, []).messages[-1].content
    assert 'No disponibles en esta ventana: OI' in prompt
    assert 'liquidaciones' in prompt and 'ignorá los ejemplos que los usen' in prompt
    assert builder.system_prompt_identity() == identity
    assert 'Nicho de esta iteración:' in prompt


def test_niche_prompt_respects_archetype_and_exit_constraints():
    catalog = {'general': [{'name': 'delta_5m', 'module': 'general'}, {'name': 'other_1h', 'module': 'general'}]}
    run = LLMRunConfig(run_id='niche', archetype='momentum_continuation', exit_constraints={'tp1_close_range': [100, 100]},
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['general']})
    builder = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    builder._semantic_lookup = {'delta_5m': {'family': 'orderflow_momentum', 'horizon': 'scalping'},
                                'other_1h': {'family': 'unrelated', 'horizon': 'intraday'}}
    message = builder.build_request(1, []).messages[-1].content
    assert builder.current_niche[0:2] == ['orderflow_momentum', 'scalping']
    assert builder.current_niche[3] in ('LONG', 'SHORT')
    assert builder.current_niche[4] == 'full'
    assert 'Nicho de esta iteración: orderflow_momentum / scalping / ' in message
    assert 'No disponibles en esta ventana:' not in message
    import json
    from backend.generator.llm_designer.iterator import StrategyIterator
    from backend.generator.llm_designer.models import IterationOutcome, IterationResult
    result = IterationResult(iteration=1, outcome=IterationOutcome.PASS)
    result._niche = builder.current_niche
    result._novelty_warning = 'Advertencia: idea similar a la iteración 2 (similitud 0.80); proponé una tesis distinta.'
    row = {'iteration': 1, 'llm_audit_json': StrategyIterator._iteration_audit_blob(result)}
    assert json.loads(row['llm_audit_json'])['niche_v1'] == builder.current_niche
    resumed = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    resumed._semantic_lookup = builder._semantic_lookup
    message = resumed.build_request(2, [], previous_results=[row]).messages[-1].content
    assert result._novelty_warning in message
    assert resumed.current_niche != builder.current_niche


def test_least_used_niche_is_seeded_and_resume_reconstructible():
    pairs = [('flow', 'scalping'), ('volume', 'intraday')]
    first = choose_niche(pairs, 'run', [])
    assert first == choose_niche(pairs, 'run', [])
    saved = SimpleNamespace(_niche=first)
    second = choose_niche(pairs, 'run', [saved])
    assert second != first
    import json
    row = {'llm_audit_json': json.dumps({'niche_v1': first})}
    assert second == choose_niche(pairs, 'run', [row])


def test_niche_direction_and_resume_after_semantic_failure():
    import json
    from backend.generator.llm_designer.models import IterationOutcome, IterationResult
    catalog = {'general': [{'name': 'delta_5m', 'module': 'general'}, {'name': 'price_5m', 'module': 'general'}]}
    run = LLMRunConfig(run_id='resume-direction', catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['general']})
    live = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    live._semantic_lookup = {'delta_5m': {'family': 'orderflow_momentum', 'horizon': 'scalping'},
                             'price_5m': {'family': 'price_level', 'horizon': 'scalping'}}
    live.build_request(1, [])
    first = live.current_niche
    assert first[3] in ('LONG', 'SHORT')
    failed = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE)
    failed._niche = first
    live.build_request(2, [], last_result=failed, previous_results=[failed])
    resumed = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    resumed._semantic_lookup = live._semantic_lookup
    saved = {'iteration': 1, 'outcome': 'fail_validate', 'llm_audit_json': json.dumps({'niche_v1': first})}
    resumed.build_request(2, [], previous_results=[saved])
    assert resumed.current_niche == live.current_niche
    assert resumed.current_archetype == live.current_archetype


def test_novelty_exact_and_jaccard_threshold():
    semantic = {f'k{i}_5m': {'family': 'flow', 'horizon': 'scalping'} for i in range(6)}
    prior = [{'iteration': 3, 'yaml_content': 'required_conditions: [' + ', '.join(f'{{indicator: k{i}_5m}}' for i in range(5)) + ']'}]
    exact, score, iteration = compare_ideas(_strategy([f'k{i}_5m' for i in range(5)]), prior, semantic)
    assert exact and score == 1 and iteration == 3
    exact, score, iteration = compare_ideas(_strategy([f'k{i}_5m' for i in range(4)]), prior, semantic)
    assert not exact and score == .8 and iteration == 3
    assert compare_ideas(_strategy(['k5_5m']), prior, semantic)[1] < .8


def test_complexity_limits_and_boundaries():
    semantic = {f'k{i}': {'family': f'f{i}'} for i in range(10)}
    assert complexity_errors(_strategy(['k0', 'k1', 'k2', 'k3'], ['k0'] * 6), semantic) == []
    errors = complexity_errors(_strategy(['k0', 'k1', 'k2', 'k3', 'k4'], ['k0'] * 7), semantic)
    assert len(errors) == 3
    assert all(any(value in error for error in errors) for value in ('4', '6', 'famil'))
