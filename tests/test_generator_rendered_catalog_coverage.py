"""Coverage of indicator names actually serialized into PromptBuilder requests.

The direct rotate_catalog measurement does not see mandatory archetype keys or
the serializer. This unit walks the public build_request path, rotates from the
names the prompt serialized, and compares that union with the effective default
catalog. It does not assert conditions a model would choose.
"""

import json
import re
from collections import Counter

from backend.backtest.indicator_availability import generator_feed_family_matches
from backend.generator.llm_designer.archetypes import get_archetype, list_archetypes
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig
from backend.registry_bootstrap import build_backtest_registry

_HEADER = re.compile(
    r"Catálogo: (\d+) claves elegibles en (\d+) familias; "
    r"esta iteración muestra (\d+) \(cobertura acumulada (\d+\.\d)%\)"
)
_SERIALIZED_NAME = re.compile(r"^  - `([^`]+)`(?: \[[^\]]*\])? \| type: ", re.M)
_OFFER_CAP = 250
_STEPS = (1, 2, 10)
_CURRENT_CATALOG_GOVERNS = (
    "**Recuerda — NAMING EXACTO**: si este mensaje incluye un catálogo ALLOWED INDICATORS actual, "
    "esa lista gobierna esta iteración por encima de las listas y ejemplos anteriores. "
    "Si no hay rotación, solo usa indicadores de la lista ALLOWED INDICATORS del prompt inicial."
)
_EXCLUSIVE_INITIAL_CATALOG = (
    "**Recuerda — NAMING EXACTO**: solo usa indicadores de la lista ALLOWED INDICATORS del prompt inicial."
)


def _rendered_names(request) -> set[str]:
    """Names emitted by serialize_catalog_for_prompt, not archetype prose."""
    return set(_SERIALIZED_NAME.findall(request.messages[-1].content))


def _walk(registry, run_id: str, steps: int) -> dict:
    run = LLMRunConfig(
        run_id=run_id,
        date_from='2026-03-01',
        date_to='2026-03-12',
        direction='BOTH',
    )
    builder = PromptBuilder(
        run,
        DesignerConfig(),
        indicator_registry=registry,
        data_dir='nonexistent-catalog-fixture',
    )
    catalog = builder._get_allowed_catalog()
    eligible = {entry['name'] for entries in catalog.values() for entry in entries}
    name_module = {
        entry['name']: module
        for module, entries in catalog.items()
        for entry in entries
    }
    ineligible_examples = {
        example.get('indicator')
        for archetype_name in list_archetypes()
        for example in get_archetype(archetype_name).example_required_indicators
        if example.get('indicator') and example.get('indicator') not in eligible
    }
    previous = []
    union: set[str] = set()
    exposure = Counter()
    recorded = []
    for step in range(1, steps + 1):
        last = None if step == 1 else IterationResult(iteration=step - 1, outcome=IterationOutcome.FAIL_PARSE)
        request = builder.build_request(step, [], last_result=last, previous_results=previous)
        text = request.messages[-1].content
        rendered = _rendered_names(request)
        header = _HEADER.search(text)
        naming = next((line for line in text.splitlines() if line.startswith('**Recuerda — NAMING EXACTO**')), '')
        catalog_at = text.find('Catálogo:')
        serialized_at = text.find('  - `')
        naming_at = text.find('**Recuerda — NAMING EXACTO**')
        archetype = builder.current_archetype
        examples = {
            example.get('indicator')
            for example in get_archetype(archetype).example_required_indicators
            if example.get('indicator')
        }
        union |= rendered
        exposure.update(rendered)
        recorded.append({
            'rendered': frozenset(rendered),
            'header': header.groups() if header else None,
            'archetype': archetype,
            'truncated': '  (... y ' in text,
            'missing_eligible_examples': frozenset(examples & eligible - rendered),
            'naming': naming,
            'catalog_before_naming': catalog_at != -1 and serialized_at != -1 and naming_at != -1 and catalog_at < serialized_at < naming_at,
            'union': len(union),
            'unshown': len(eligible - union),
            'spread': {
                module: (max(exposure[name] for name in names) - min(exposure[name] for name in names))
                if names else None
                for module, names in (
                    (module, {entry['name'] for entry in entries})
                    for module, entries in catalog.items()
                )
            },
        })
        previous.append({
            'iteration': step,
            'outcome': 'fail_parse',
            'llm_audit_json': json.dumps({'catalog_exposure_v1': sorted(rendered)}),
        })
    return {
        'eligible': frozenset(eligible),
        'modules': {module: len(entries) for module, entries in catalog.items()},
        'name_module': name_module,
        'excluded': set(run.catalog_snapshot.get('excluded_families', {})),
        'ineligible_examples': frozenset(name for name in ineligible_examples if name),
        'steps': recorded,
    }


def test_rendered_request_catalog_coverage_against_effective_default():
    registry, _, _ = build_backtest_registry()
    first = _walk(registry, 'rendered-coverage-seed', 10)
    repeated = _walk(registry, 'rendered-coverage-seed', 10)
    other = _walk(registry, 'rendered-coverage-other-seed', 1)

    assert first['steps'] == repeated['steps']
    assert other['steps'][0]['rendered'] != first['steps'][0]['rendered']
    assert other['steps'][0]['rendered'] <= first['eligible']

    modules = first['modules']
    eligible = first['eligible']
    assert modules == {'general': 173, 'orderflow': 428, 'technical': 123}
    assert len(eligible) == 724
    assert set(modules) == {'general', 'orderflow', 'technical'}
    assert first['excluded'] == {'oi', 'liquidations'}
    assert not any(
        generator_feed_family_matches(family, name)
        for name in eligible
        for family in ('oi', 'liquidations')
    )
    rendered_union = set().union(*(step['rendered'] for step in first['steps']))
    assert first['ineligible_examples'].isdisjoint(eligible)
    assert first['ineligible_examples'].isdisjoint(rendered_union)

    running = set()
    for index, step in enumerate(first['steps'], start=1):
        rendered = set(step['rendered'])
        running |= rendered
        assert step['header'] is not None, index
        declared, families, shown, coverage = step['header']
        assert int(declared) == len(eligible)
        assert int(families) == 13
        assert int(shown) == len(rendered)
        assert float(coverage) == float(f'{100 * len(running) / len(eligible):.1f}')
        assert not step['truncated']
        assert rendered <= eligible
        assert not step['missing_eligible_examples'], (index, step['archetype'], step['missing_eligible_examples'])
        counts = Counter(first['name_module'][name] for name in rendered)
        assert counts['orderflow'] <= _OFFER_CAP
        assert all(count <= _OFFER_CAP for count in counts.values())
        if index in _STEPS:
            assert counts == Counter({'general': 173, 'orderflow': 250, 'technical': 123}), (index, counts)
            assert len(rendered) == 546
        assert step['union'] == len(running)

    assert first['steps'][0]['union'] == 546
    assert first['steps'][0]['union'] < len(eligible)
    assert first['steps'][1]['union'] == 724
    assert first['steps'][1]['unshown'] == 0
    assert first['steps'][9]['union'] == 724
    assert first['steps'][9]['unshown'] == 0
    assert all(spread <= 1 for spread in first['steps'][1]['spread'].values())
    assert all(spread <= 1 for spread in first['steps'][9]['spread'].values())
    assert float(first['steps'][1]['header'][3]) == 100.0
    assert float(first['steps'][9]['header'][3]) == 100.0
    assert first['steps'][0]['naming'] == ''
    for index in (2, 10):
        step = first['steps'][index - 1]
        assert step['catalog_before_naming']
        assert step['naming'] == _CURRENT_CATALOG_GOVERNS
        assert _EXCLUSIVE_INITIAL_CATALOG not in step['naming']
        assert 'Si no hay rotación, solo usa indicadores de la lista ALLOWED INDICATORS del prompt inicial.' in step['naming']
