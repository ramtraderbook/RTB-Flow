import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import generator_routes as routes
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.tests.generator.test_strategy_brief_entrypoints import make_run


@pytest.mark.parametrize('excluded', [False, True])
def test_prompt_oi_guidance_follows_exclusion(excluded):
    run = make_run()
    run.enabled_archetypes = (['momentum_continuation', 'positioning_squeeze_continuation'] if excluded
                              else ['positioning_squeeze_continuation'])
    if excluded:
        run.catalog_snapshot['excluded_families'] = {'oi': {'reason': 'excluida'}}
    builder = PromptBuilder(run, DesignerConfig(provider='test'))
    request = builder.build_request(1, [])
    text = request.system_prompt + request.get_user_text()
    if excluded:
        assert 'positioning_squeeze_continuation' not in text
        assert 'oi_trend' not in text.lower()
        assert 'oi_change' not in text.lower()
    else:
        assert 'positioning_squeeze_continuation' in text
        assert 'oi_trend' in text.lower()


def test_oi_exclusion_preserves_rules_and_does_not_echo_derived_keys():
    from backend.signals.semantic_validator import SemanticIssue
    run = make_run()
    run.catalog_snapshot['excluded_families'] = {'oi': {'reason': 'Excluida por el operador'}}
    builder = PromptBuilder(run, DesignerConfig(provider='test'))
    request = builder.build_request(1, [])
    text = request.system_prompt + request.get_user_text()
    assert 'NUNCA uses campo `timeframe`' in text
    assert 'No curve fitting por feedback' in text
    issue = SemanticIssue(rule_id='R01', message='Usá VWAP para confirmar.',
                          offending_indicators=['bar_stats_4h_avg_oi_change'])
    retry = builder.build_semantic_retry_request([issue], [], 1).get_user_text()
    assert 'Usá VWAP para confirmar.' in retry
    assert 'bar_stats_4h_avg_oi_change' not in retry


def test_oi_only_archetype_rejected():
    run = make_run()
    run.enabled_archetypes = ['positioning_squeeze_continuation']
    run.catalog_snapshot['excluded_families'] = {'oi': {'reason': 'Excluida por el operador'}}
    with pytest.raises(ValueError, match='OI'):
        PromptBuilder(run, DesignerConfig(provider='test'))


@pytest.mark.parametrize('version', ['system_prompt.txt', 'system_prompt_v2.txt'])
def test_oi_exclusion_preserves_other_template_rules(version):
    from backend.generator.llm_designer.prompt_builder import _load_template
    text = PromptBuilder._without_oi_guidance(_load_template(version))
    for rule in (
        'No curve fitting por feedback', 'evita micro-ajustes como `70 → 72`',
        '**Solución**: pair con filtro selectivo de otra family',
        '`volume_*_regime == "HIGH"/"EXPLOSIVE"`', '`delta_dominance_*`',
        '`price_above_vwap_session`', '`cvd_change_5m > 0` + `volume_5m_regime == "HIGH"`',
        'sin ancla causal (VWAP/estructura)', 'VWAP position/taps, previous high/low taps/breakouts',
        '`cvd_direction_*_bullish`, `delta_accum_24bars_*_bullish`',
        'momentum direccional (`delta_*`, `cvd_direction_*`',
        '¿El nombre incluye el timeframe? `delta_5m`, `volume_5m_regime`',
    ):
        assert rule in text


@pytest.mark.parametrize('v2', [False, True])
def test_oi_exclusion_preserves_unrelated_system_prompt_lines(v2):
    from backend.generator.features import GeneratorFeatures
    run = make_run()
    config = DesignerConfig(provider='test')
    config.features = GeneratorFeatures(system_prompt_v2_v1=v2)
    allowed = PromptBuilder(run, config).build_request(1, []).system_prompt
    run = make_run()
    run.catalog_snapshot['excluded_families'] = {'oi': {'reason': 'Excluida por el operador'}}
    excluded = PromptBuilder(run, config).build_request(1, []).system_prompt
    import re
    for line in allowed.splitlines():
        if line.strip() and not re.search(r'\boi\b|\boi_', line, re.I):
            assert line in excluded.splitlines()


@pytest.mark.parametrize('value', [['unknown'], 'oi', None, [1]])
@pytest.mark.parametrize('endpoint', ['/api/generator/llm/preflight', '/api/generator/llm/milestones'])
def test_invalid_excluded_families_rejected_before_launch(endpoint, value, monkeypatch):
    from unittest.mock import MagicMock
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, '_holdout_oi_error', lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, '_preflight_prompt_tokens', lambda *args, **kwargs: 100)
    monkeypatch.setattr(routes, '_preflight_launch_checks', lambda *args: {'milestone_configured': True, 'engine_available': True, 'run_in_progress': None, 'config_errors': []})
    monkeypatch.setattr(routes, '_milestone_coordinator', MagicMock())
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(endpoint, json={'strategy_brief': 'scalping', 'run_config': {
            'date_from': '2026-03-01', 'date_to': '2026-03-31',
            'indicator_filters': {'exclude_families': value}}})
    assert response.status_code == 422
    assert 'indicator_filters.exclude_families solo admite' in response.text
