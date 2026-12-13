"""Rendered request budgets measured against detached master b7597214."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig


@pytest.mark.parametrize('v2', [False, True], ids=['v1', 'v2'])
@pytest.mark.parametrize('case', ['first', 'pass', 'pf_failure'])
def test_rendered_request_budget(v2, case):
    catalog = {
        'orderflow': [{'name': name, 'module': 'orderflow'} for name in
                      ('delta_accum_24bars_5m', 'absorption_buy_cluster_5m')],
        'general': [{'name': name, 'module': 'general'} for name in
                    ('volume_5m_regime', 'price_above_vwap_session')],
        'technical': [{'name': 'rsi_5m', 'module': 'technical'}],
    }
    run = LLMRunConfig(run_id='budget-fixture', direction='LONG',
                       date_from='2026-03-01', date_to='2026-03-12',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': list(catalog)})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=v2)
    builder = PromptBuilder(run, config, use_nautilus=False)
    assert len(builder._viable_archetypes) >= 2
    if case == 'first':
        request = builder.build_request(1, [])
    else:
        last = IterationResult(iteration=1, outcome=IterationOutcome.PASS if case == 'pass' else IterationOutcome.FAIL_FITNESS,
                               filter_failures=[] if case == 'pass' else ['screening_financial_prefilter: profit_factor'],
                               backtest_metrics={'profit_factor': 0.7, 'total_trades': 20} if case == 'pf_failure' else {})
        request = builder.build_request(2, [], last_result=last, previous_results=[last])
    estimate = (len(request.system_prompt) + sum(len(message.content) for message in request.messages)) // 4
    # Same fixture, detached master b7597214; includes system and every message.
    master_estimates = {
        ('first', False): 7671, ('first', True): 7680,
        ('pass', False): 5552, ('pass', True): 5590,
        ('pf_failure', False): 5601, ('pf_failure', True): 5656,
    }
    assert estimate <= master_estimates[case, v2]


@pytest.mark.parametrize('v2', [False, True], ids=['v1', 'v2'])
def test_rendered_request_budget_real_pass(v2):
    catalog = {
        'orderflow': [{'name': name, 'module': 'orderflow'} for name in
                      ('delta_accum_24bars_5m', 'absorption_buy_cluster_5m')],
        'general': [{'name': name, 'module': 'general'} for name in
                    ('volume_5m_regime', 'price_above_vwap_session')],
        'technical': [{'name': 'rsi_5m', 'module': 'technical'}],
    }
    run = LLMRunConfig(run_id='budget-fixture', direction='LONG',
                       date_from='2026-03-01', date_to='2026-03-12',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': list(catalog)})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=v2)
    builder = PromptBuilder(run, config, use_nautilus=False)
    last = IterationResult(iteration=1, outcome=IterationOutcome.PASS, passed=True)
    request = builder.build_request(2, [], last_result=last, previous_results=[last])
    estimate = (len(request.system_prompt) + sum(len(message.content) for message in request.messages)) // 4
    # Detached master b7597214, same full rendered request and real PASS.
    assert estimate <= {False: 5640, True: 5678}[v2]


@pytest.mark.parametrize('lane', ['classic', 'milestone'])
@pytest.mark.parametrize('v2', [False, True])
@pytest.mark.parametrize('brief', ['', 'Reversion VAH VAL con rechazo y flujo'])
@pytest.mark.parametrize('iteration', [1, 2])
def test_small_catalog_budget(lane, v2, brief, iteration):
    catalog = {module: [dict(module=module, name=name)] for module, name in
               [('technical', 'rsi_5m'), ('orderflow', 'delta_current_5m')]}
    run = LLMRunConfig(run_id='offline', direction='LONG', strategy_brief=brief,
                       date_from='2026-03-01', date_to='2026-03-31',
                       fitness_targets={'min_trades': 10},
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': list(catalog)})
    if lane == 'milestone':
        run.date_to = '2026-03-24'
        run.design_window = {'date_from': run.date_from, 'date_to': run.date_to}
        run.holdout_window = {'date_from': '2026-03-25', 'date_to': '2026-03-31'}
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=v2)
    builder = PromptBuilder(run, config, use_nautilus=True)
    previous = SimpleNamespace(outcome='fail_fitness', rejection_layer='fitness', filter_failures=[],
                               backtest_metrics={'total_trades': 20, 'profit_factor': 0.8})
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS)
    request = builder.build_request(iteration, [], **({} if iteration == 1 else
                                     dict(last_result=last, previous_results=[previous])))
    text = request.messages[-1].content
    assert brief in text and 'rsi_5m' in text and 'delta_current_5m' in text
    if iteration == 2 and v2:
        assert 'PF<1: 1' in text
    estimate = (len(request.system_prompt) + sum(len(message.content) for message in request.messages)) // 4
    # b7597214; lane windows have equal length for these fixtures.
    baseline = {(1, False, False): 7478, (1, True, False): 7487,
                (1, False, True): 7487, (1, True, True): 7496,
                (2, False, False): 5421, (2, False, True): 5430,
                (2, True, False): 5475, (2, True, True): 5484}
    assert estimate <= baseline[iteration, v2, bool(brief)]
