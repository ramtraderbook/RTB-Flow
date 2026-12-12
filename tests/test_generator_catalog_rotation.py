import json
import math

from backend.api.generator_routes import LLMRunBody, _build_llm_run_config
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig, IterationResult, IterationOutcome
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig

from backend.generator.llm_designer.diversity import rotate_catalog, exposure_counts


def test_request_default_and_explicit_modules():
    body = LLMRunBody(strategy_brief='test')
    run = _build_llm_run_config(body, 'run')
    assert run.indicator_filters['modules'] == ['general', 'orderflow', 'technical']
    body.run_config.indicator_filters = {'modules': ['orderflow']}
    assert _build_llm_run_config(body, 'run').indicator_filters['modules'] == ['orderflow']


def test_audit_carries_exposure_for_all_outcomes():
    for outcome in (IterationOutcome.PASS, IterationOutcome.FAIL_PARSE):
        result = IterationResult(iteration=1, outcome=outcome)
        result._catalog_exposure = ['one', 'two']
        assert json.loads(StrategyIterator._iteration_audit_blob(result))['catalog_exposure_v1'] == ['one', 'two']


def test_prompt_rotation_resume_includes_full_catalog_each_iteration():
    catalog = _catalog(300)
    run = LLMRunConfig(run_id='resume', catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['general']})
    builder = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    first = builder.build_request(1, []).messages[-1].content
    keys = builder.current_catalog_exposure
    assert len(keys) == 250
    assert 'Catálogo: 300 claves elegibles' in first
    row = {'llm_audit_json': json.dumps({'catalog_exposure_v1': keys})}
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
    resumed = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    second = resumed.build_request(2, [], last_result=last, previous_results=[row]).messages[-1].content
    assert len(set(keys) | set(resumed.current_catalog_exposure)) == 300
    assert 'cobertura acumulada 100.0%' in second
    for name in resumed.current_catalog_exposure:
        assert f'`{name}`' in second


def test_required_archetype_slot_survives_rotation(monkeypatch):
    from types import SimpleNamespace
    from backend.generator.llm_designer import archetypes
    catalog = _catalog(300)
    run = LLMRunConfig(run_id='required', catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['general']})
    builder = PromptBuilder(run, DesignerConfig(), use_nautilus=False)
    builder._semantic_lookup = {'key_299': {'family': 'essential', 'horizon': 'intraday'}}
    arch = SimpleNamespace(example_required_indicators=[{'indicator': 'key_298'}],
                           required_families=[SimpleNamespace(family='essential', horizons=['intraday'], min_count=1)])
    monkeypatch.setattr(archetypes, 'get_archetype', lambda _: arch)
    # Heavily exposed required keys would otherwise fall outside the next slice.
    rows = [['key_298', 'key_299']] * 5
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
    builder.build_request(2, [], last_result=last, previous_results=rows)
    assert {'key_298', 'key_299'} <= set(builder.current_catalog_exposure)


def test_real_default_registry_eligible_count():
    from backend.registry_bootstrap import build_backtest_registry
    registry, _, _ = build_backtest_registry()
    run = LLMRunConfig(run_id='count', date_from='2026-03-01', date_to='2026-03-12')
    builder = PromptBuilder(run, DesignerConfig(), indicator_registry=registry, data_dir='nonexistent-catalog-fixture')
    names = {e['name'] for entries in builder._get_allowed_catalog().values() for e in entries}
    from backend.backtest.indicator_availability import generator_feed_family_matches
    assert len(names) > 0
    assert not any(generator_feed_family_matches(family, name) for name in names for family in ('oi', 'liquidations'))


def _catalog(n):
    return {'general': [{'name': f'key_{i}', 'module': 'general'} for i in range(n)]}


def test_rotation_covers_catalog_and_is_deterministic():
    catalog = _catalog(523)
    history = []
    for _ in range(math.ceil(523 / 250)):
        selected = rotate_catalog(catalog, 'run-one', exposure_counts(history), 250)
        assert selected == rotate_catalog(catalog, 'run-one', exposure_counts(history), 250)
        history.append([e['name'] for e in selected['general']])
    assert len(set().union(*map(set, history))) == 523
    assert rotate_catalog(catalog, 'run-two', {}, 250) != rotate_catalog(catalog, 'run-one', {}, 250)


def test_required_keys_and_resumed_audit():
    catalog = _catalog(300)
    first = rotate_catalog(catalog, 'run', {}, 250, {'key_299'})
    keys = [e['name'] for e in first['general']]
    assert 'key_299' in keys and len(keys) == 250
    live = exposure_counts([keys])
    resumed = exposure_counts([{'llm_audit_json': json.dumps({'catalog_exposure_v1': keys})}])
    assert resumed == live
    assert rotate_catalog(catalog, 'run', resumed, 250) == rotate_catalog(catalog, 'run', live, 250)


def _default_shaped_catalog():
    """Offline stand-in for the effective default modules, one above the offer cap."""
    return {
        'general': [{'name': f'g_{i}', 'module': 'general'} for i in range(260)],
        'orderflow': [{'name': f'o_{i}', 'module': 'orderflow'} for i in range(100)],
        'technical': [{'name': f't_{i}', 'module': 'technical'} for i in range(40)],
    }


def test_offered_coverage_distribution_is_not_chosen_and_ignores_screening_returns():
    from backend.generator.llm_designer.diversity import choose_niche, compare_ideas
    catalog = _default_shaped_catalog()
    eligible = {entry['name'] for entries in catalog.values() for entry in entries}
    history = []
    offered_union = set()
    steps = max(math.ceil(len(entries) / 250) for entries in catalog.values())
    for _ in range(steps):
        selected = rotate_catalog(catalog, 'synthetic-default', exposure_counts(history), 250)
        assert selected == rotate_catalog(catalog, 'synthetic-default', exposure_counts(history), 250)
        offered = [entry['name'] for entries in selected.values() for entry in entries]
        offered_union |= set(offered)
        history.append(offered)
        for module, entries in catalog.items():
            counts = [exposure_counts(history)[entry['name']] for entry in entries]
            assert max(counts) - min(counts) <= 1
    assert offered_union == eligible
    offered_last = set(history[-1])
    chosen = ['g_0', 'g_1', 'o_0', 't_0']
    assert set(chosen) != offered_last and set(chosen) < eligible
    semantic = {name: {'family': 'flow', 'horizon': 'scalping'} for name in eligible}
    chosen_yaml = 'required_conditions: [' + ', '.join(f'{{indicator: {name}}}' for name in chosen) + ']'
    low_pnl = {'iteration': 2, 'yaml_content': chosen_yaml, 'fitness_json': {'total_pnl': -5000, 'win_rate': 0.1}}
    high_pnl = {'iteration': 3, 'yaml_content': 'required_conditions: [{indicator: g_9}]',
                'fitness_json': {'total_pnl': 1_000_000, 'win_rate': 1}}
    exact, score, iteration = compare_ideas(
        {'required_conditions': [{'indicator': name} for name in chosen]}, [high_pnl, low_pnl], semantic)
    assert exact and score == 1 and iteration == 2
    partial = chosen[:3]
    exact, score, iteration = compare_ideas(
        {'required_conditions': [{'indicator': name} for name in partial]}, [low_pnl], semantic)
    assert not exact and score == 0.75 and iteration == 2
    four = [f'g_{i}' for i in range(4)]
    five = [f'g_{i}' for i in range(5)]
    prior = [{'iteration': 4, 'yaml_content': 'required_conditions: [' + ', '.join(f'{{indicator: {name}}}' for name in five) + ']',
              'fitness_json': {'total_pnl': 999}}]
    exact, score, iteration = compare_ideas(
        {'required_conditions': [{'indicator': name} for name in four]}, prior, semantic)
    assert not exact and score == 0.8 and iteration == 4
    pairs = [('orderflow_momentum', 'scalping'), ('volume_regime', 'intraday')]
    first = choose_niche(pairs, 'dist', [])
    rich = {'llm_audit_json': json.dumps({'niche_v1': first}), 'fitness_json': {'total_pnl': 1_000_000}}
    poor = {'llm_audit_json': json.dumps({'niche_v1': first}), 'fitness_json': {'total_pnl': -1}}
    assert choose_niche(pairs, 'dist', [rich]) == choose_niche(pairs, 'dist', [poor])
    directions = set()
    rows = []
    for _ in range(8):
        niche = choose_niche(pairs, 'dist', rows)
        directions.add(niche[3])
        rows.append({'llm_audit_json': json.dumps({'niche_v1': niche})})
    assert directions == {'LONG', 'SHORT'}


def test_effective_default_catalog_offered_coverage_is_deterministic():
    from backend.registry_bootstrap import build_backtest_registry
    registry, _, _ = build_backtest_registry()
    run = LLMRunConfig(run_id='effective-default', date_from='2026-03-01', date_to='2026-03-12', direction='BOTH')
    builder = PromptBuilder(run, DesignerConfig(), indicator_registry=registry, data_dir='nonexistent-catalog-fixture')
    catalog = builder._get_allowed_catalog()
    eligible = {entry['name'] for entries in catalog.values() for entry in entries}
    assert eligible
    assert set(catalog) <= {'general', 'orderflow', 'technical'}
    history = []
    offered_union = set()
    steps = max(math.ceil(len(entries) / 250) for entries in catalog.values())
    for _ in range(steps):
        selected = rotate_catalog(catalog, 'effective-default', exposure_counts(history), 250)
        assert selected == rotate_catalog(catalog, 'effective-default', exposure_counts(history), 250)
        offered = [entry['name'] for entries in selected.values() for entry in entries]
        assert set(offered) != eligible or all(len(entries) <= 250 for entries in catalog.values())
        offered_union |= set(offered)
        history.append(offered)
    counts = exposure_counts(history)
    assert offered_union == eligible
    for entries in catalog.values():
        module_counts = [counts[entry['name']] for entry in entries]
        assert max(module_counts) - min(module_counts) <= 1
    builder.build_request(1, [])
    if builder.current_niche is not None:
        text = builder.build_request(1, []).messages[-1].content
        assert f"direction del YAML: `{builder.current_niche[3]}`." in text
