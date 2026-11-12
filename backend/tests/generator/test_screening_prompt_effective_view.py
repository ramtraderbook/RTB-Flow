"""Prompt examples and repair candidates must honor the effective Cribado view."""
from types import SimpleNamespace

import pytest

from backend.generator.llm_designer.archetypes import render_archetype_prompt_section
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.nautilus_indicator_gate import is_cribado_supported
from backend.signals.semantic_validator import SemanticIssue, Severity, load_semantic_catalog


def make_builder():
    builder = object.__new__(PromptBuilder)
    builder._use_nautilus = True
    builder._semantic_lookup = load_semantic_catalog()
    builder._current_archetype = 'mean_reversion_rejection'
    builder._run = SimpleNamespace(catalog_snapshot={'allowed_catalog': {
        'depth': [{'name': name, 'module': 'depth'} for name in (
            'bid_wall_count', 'sat_on_bid', 'exhaustion_nearest_above')],
        'general': [{'name': 'volume_5m', 'module': 'general'}],
    }})
    return builder


def test_archetype_does_not_coach_blocked_wall():
    assert not is_cribado_supported('depth', 'bid_wall_count')
    assert 'indicator: "bid_wall_count"' not in render_archetype_prompt_section('mean_reversion_rejection')


@pytest.mark.parametrize('mode', ['r01', 'ra01', 'retry'])
def test_repair_uses_effective_snapshot(mode):
    builder = make_builder()
    last = SimpleNamespace(filter_failures=['R01: `sat_on_bid`', 'RA01: missing'])
    if mode == 'r01':
        text = builder._build_r01_filter_candidates_snippet(last)
    elif mode == 'ra01':
        text = builder._build_ra01_candidates_snippet(last)
    else:
        builder._cfg = SimpleNamespace(semantic_repair_attempts=1, model='test', temperature=0.7, max_tokens=20)
        builder._strategy_brief_context = ''
        builder._system_tpl = 'system'
        issue = SemanticIssue(rule_id='RA01', message='missing', severity=Severity.ERROR,
            offending_indicators=[], details={'required_family_missing': 'orderflow_reversal',
                                             'required_horizon_missing': ['scalping']})
        text = builder.build_semantic_retry_request([issue], [], 1).messages[-1].content
    assert not any('- `' + key + '`' in text for key in ('bid_wall_count', 'exhaustion_nearest_above'))
