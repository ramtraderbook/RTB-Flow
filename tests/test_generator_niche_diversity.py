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


def _both_catalog():
    return {'general': [
        {'name': 'delta_5m', 'module': 'general'},
        {'name': 'volume_5m', 'module': 'general'},
        {'name': 'price_5m', 'module': 'general'},
        {'name': 'event_5m', 'module': 'general'},
    ]}


def _both_semantic():
    return {
        'delta_5m': {'family': 'orderflow_momentum', 'horizon': 'scalping', 'role_hint': 'filter'},
        'volume_5m': {'family': 'volume_regime', 'horizon': 'scalping', 'role_hint': 'filter'},
        'price_5m': {'family': 'price_level', 'horizon': 'scalping', 'role_hint': 'filter'},
        'event_5m': {'family': 'orderflow_event', 'horizon': 'scalping', 'role_hint': 'filter'},
    }


def _arm(builder):
    builder._semantic_lookup = _both_semantic()
    builder._viable_archetypes = ['momentum_continuation', 'breakout_confirmation']
    builder._current_archetype = 'momentum_continuation'
    builder._archetype_rr_index = 1


def _user_text(builder, iteration, last=None, previous=None, last_directions=None, hypothesis_direction=None):
    request = builder.build_request(
        iteration, [], last_result=last, previous_results=previous,
        last_directions=last_directions, hypothesis_direction=hypothesis_direction,
    )
    return request.messages[-1].content


def _assert_yaml_direction_matches_niche(text, niche):
    planned = niche[3]
    other = 'SHORT' if planned == 'LONG' else 'LONG'
    assert f'direction del YAML: `{planned}`.' in text
    assert f'generá `direction: {other}`' not in text
    assert f'DEBE ser `direction: {other}`' not in text
    if '**Dirección**:' in text:
        assert f'**Dirección**: {planned}' in text
    if 'direction DEBE ser exactamente' in text:
        assert f'direction DEBE ser exactamente `{planned}`' in text


def test_both_prompt_direction_matches_planned_niche_on_rotation_resume_and_retry():
    import json
    from backend.generator.llm_designer.models import IterationOutcome, IterationResult
    catalog = _both_catalog()
    run = LLMRunConfig(run_id='both-agree', direction='BOTH',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['general']})
    live = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    _arm(live)
    previous = []
    seen = set()
    archetypes = set()
    produced = (IterationOutcome.FAIL_VALIDATE, IterationOutcome.FAIL_PARSE, IterationOutcome.FAIL_PARSE)
    for iteration in (1, 2, 3):
        last = None if iteration == 1 else IterationResult(iteration=iteration - 1, outcome=produced[iteration - 2])
        last_directions = [previous[-1]['direction_seen']] * 3 if previous else ['LONG', 'LONG', 'LONG']
        text = _user_text(live, iteration, last, previous, last_directions)
        niche = live.current_niche
        assert niche is not None and niche[3] in ('LONG', 'SHORT')
        _assert_yaml_direction_matches_niche(text, niche)
        assert tuple(niche) not in seen
        seen.add(tuple(niche))
        archetypes.add(live.current_archetype)
        previous.append({
            'iteration': iteration, 'outcome': produced[iteration - 1].value,
            'direction_seen': niche[3],
            'llm_audit_json': json.dumps({'niche_v1': niche, 'catalog_exposure_v1': list(live.current_catalog_exposure)}),
        })
    assert archetypes == {'momentum_continuation', 'breakout_confirmation'}
    resumed = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    _arm(resumed)
    replay = [{k: v for k, v in row.items() if k != 'direction_seen'} for row in previous]
    text = _user_text(resumed, 4, IterationResult(iteration=3, outcome=IterationOutcome.FAIL_PARSE), replay,
                      [previous[-1]['direction_seen']] * 3)
    fresh = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    _arm(fresh)
    fresh_text = _user_text(fresh, 4, IterationResult(iteration=3, outcome=IterationOutcome.FAIL_PARSE), replay,
                            [previous[-1]['direction_seen']] * 3)
    assert resumed.current_niche == fresh.current_niche
    assert tuple(resumed.current_niche) not in seen
    _assert_yaml_direction_matches_niche(text, resumed.current_niche)
    _assert_yaml_direction_matches_niche(fresh_text, fresh.current_niche)


def test_hypothesis_direction_constrains_both_niche_and_prompt():
    catalog = _both_catalog()
    run = LLMRunConfig(run_id='both-hypothesis', direction='BOTH',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['general']})
    probe = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    _arm(probe)
    probe.build_request(1, [])
    opposite = 'SHORT' if probe.current_niche[3] == 'LONG' else 'LONG'
    constrained = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    _arm(constrained)
    text = _user_text(constrained, 1, hypothesis_direction=opposite)
    assert constrained.current_niche[3] == opposite
    _assert_yaml_direction_matches_niche(text, constrained.current_niche)


def test_fixed_direction_and_legacy_both_without_niche_unchanged():
    catalog = _both_catalog()
    for fixed in ('LONG', 'SHORT'):
        run = LLMRunConfig(run_id=f'fixed-{fixed}', direction=fixed,
                           catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['general']})
        builder = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
        _arm(builder)
        text = builder.build_request(1, []).messages[-1].content
        assert builder.current_niche[3] == fixed
        assert f'**Dirección**: {fixed}' in text
        assert 'direction del YAML:' not in text
        assert builder._resolve_direction() == fixed
    legacy = LLMRunConfig(run_id='legacy-both', direction='BOTH',
                          catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['general']})
    builder = PromptBuilder(legacy, DesignerConfig(), use_nautilus=False)
    builder._semantic_lookup = {}
    from backend.generator.llm_designer.models import IterationOutcome, IterationResult
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
    text = builder.build_request(2, [], last_result=last, last_directions=['LONG']).messages[-1].content
    assert builder.current_niche is None
    assert 'direction del YAML:' not in text
    assert 'generá `direction: SHORT`' in text
    assert {builder._resolve_direction() for _ in range(100)} == {'LONG', 'SHORT'}
