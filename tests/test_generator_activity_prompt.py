from dataclasses import replace

from backend.generator.llm_designer.models import DesignerConfig, IterationResult, IterationOutcome
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig
from types import SimpleNamespace
import yaml

from test_llm_generator_fixes import TestPromptBuilderDirection as _RegistryFixture


def test_v2_prompt_uses_run_activity_target_without_changing_system_identity():
    run = LLMRunConfig(run_id="activity", date_from="2026-03-01", date_to="2026-03-12", fitness_targets={"min_trades": 10})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=True)
    registry = _RegistryFixture()._make_stub_registry()
    builder = PromptBuilder(run, config, indicator_registry=registry)
    identity = builder.system_prompt_identity()
    request = builder.build_request(iteration=1, history=[])
    prompt = request.messages[-1].content
    assert "12 days" in prompt
    assert "10 trades" in prompt
    assert "0.83 trades/day" in prompt
    assert builder.system_prompt_identity() == identity


def test_feedback_cumulative_tally_is_bounded_and_actionable():
    run = LLMRunConfig(run_id="activity", date_from="2026-03-01", date_to="2026-03-12", fitness_targets={"min_trades": 10})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=True)
    builder = PromptBuilder(run, config, indicator_registry=_RegistryFixture()._make_stub_registry())
    previous = [
        SimpleNamespace(outcome="fail_fitness", rejection_layer="fitness", filter_failures=[], backtest_metrics={"total_trades": 0, "profit_factor": 0}),
        SimpleNamespace(outcome="fail_fitness", rejection_layer="fitness", filter_failures=[], backtest_metrics={"total_trades": 9, "profit_factor": 0}),
        SimpleNamespace(outcome="fail_fitness", rejection_layer="fitness", filter_failures=["Profit Factor 0.8 < 1"], backtest_metrics={"total_trades": 10, "profit_factor": 0.8}),
        SimpleNamespace(outcome="fail_validate", rejection_layer="fire_rate", filter_failures=[], backtest_metrics={}),
        SimpleNamespace(outcome="fail_validate", rejection_layer="archetype", filter_failures=[], backtest_metrics={}),
        SimpleNamespace(outcome="fail_validate", rejection_layer="parse", filter_failures=[], backtest_metrics={}),
    ]
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE)
    request = builder.build_request(iteration=2, history=[], last_result=last, previous_results=previous)
    prompt = request.messages[-1].content
    for label in ("zero trades: 1", "below activity floor: 1", "PF<1: 1", "fire_rate: 1", "archetype: 1", "parse/validate: 1"):
        assert label in prompt
    assert "faster-triggering anchors" in prompt
    assert "thesis/exits" in prompt
    assert "selective anchor" in prompt
    long_request = builder.build_request(iteration=2, history=[], last_result=last, previous_results=previous * 1000)
    assert len(long_request.messages[-1].content) < len(prompt) + 100


def test_exit_table_preserves_actual_constrained_values():
    from backend.generator.llm_designer.prompt_builder import _exit_diversity_feedback
    strategy = {'exit_config': {'stop_loss': {'type': 'pct', 'value': 1.15}, 'tp1_rr': 1.25,
                                'tp1_close_pct': 50, 'max_hold_seconds': 7600}}
    row = {'iteration': 1, 'outcome': 'fail_fitness', 'yaml_content': yaml.safe_dump(strategy)}
    table = _exit_diversity_feedback([row])
    assert '| 1 | 1.15 | 1.25 | 50 | none | 7600s |' in table
    assert '1-1.5' not in table and '2-3h' not in table
    run = LLMRunConfig(run_id='narrow-exits', date_from='2026-03-01', date_to='2026-03-12', exit_constraints={'sl_range': [1.1, 1.2],
        'tp1_range': [1.23, 1.27], 'max_hold_range': [7500, 7700]})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=True)
    builder = PromptBuilder(run, config, indicator_registry=_RegistryFixture()._make_stub_registry())
    last = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS, yaml_content=row['yaml_content'])
    prompt = builder.build_request(2, [], last_result=last, previous_results=[row]).messages[-1].content
    assert '| 1 | 1.15 | 1.25 | 50 | none | 7600s |' in prompt


def test_v2_exit_diversity_table_warning_and_screening_exception():
    run = LLMRunConfig(run_id='exits', date_from='2026-03-01', date_to='2026-03-12',
                       exit_constraints={'sl_range': [1.0, 1.5], 'trailing_types': ['structure']})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=True)
    builder = PromptBuilder(run, config, indicator_registry=_RegistryFixture()._make_stub_registry())
    strategy = {'stop_loss': {'type': 'fixed_pct', 'value': 1.2},
                'take_profit': {'type': 'rr_ratio', 'value': 2.0},
                'exit_config': {'tp1_close_pct': 50, 'max_hold_seconds': 7200,
                                'trailing': {'enabled': True, 'type': 'structure'}}}
    rows = [IterationResult(iteration=i, outcome=IterationOutcome.FAIL_FITNESS,
                            yaml_content=yaml.safe_dump(strategy)) for i in range(1, 4)]
    prompt = builder.build_request(iteration=4, history=[], last_result=rows[-1], previous_results=rows).messages[-1].content
    assert 'Used exit styles' in prompt
    for value in ('TP1 RR', 'partial', 'trailing', 'max hold', '2.0', '50', 'structure'):
        assert value in prompt
    assert 'different exit style than the last 2 iterations' in prompt
    assert 'within the configured exit_constraints' in prompt
    assert 'Warning: repeated exit style' in prompt
    rows[-1].outcome = IterationOutcome.PASS
    rows[-1].passed = True
    rows[-1]._rejection_metrics = {'screening_evidence': {'activity_gate': {'verdict': 'candidate'},
                                                           'financial_prefilter': {'verdict': 'candidate'}}}
    prompt = builder.build_request(iteration=4, history=[], last_result=rows[-1], previous_results=rows).messages[-1].content
    assert 'may refine' in prompt
    assert 'Warning: repeated exit style' in prompt
    rows[-1].outcome = IterationOutcome.FAIL_FITNESS
    rows[-1].passed = False
    rows[-1]._rejection_metrics = {}
    rows[-1].backtest_metrics = {'holdout': {'passed': True}}
    prompt = builder.build_request(iteration=4, history=[], last_result=rows[-1], previous_results=rows * 100).messages[-1].content
    assert 'different exit style than the last 2 iterations' in prompt
    assert len(prompt) < 40000


def test_exit_feedback_resumed_rows_are_bounded_and_do_not_use_holdout():
    run = LLMRunConfig(run_id='exits', date_from='2026-03-01', date_to='2026-03-12')
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=True)
    builder = PromptBuilder(run, config, indicator_registry=_RegistryFixture()._make_stub_registry())
    strategy = {'exit_config': {'stop_loss': {'type': 'pct', 'value': 1.2}, 'tp1_rr': 2,
                                'tp1_close_pct': 50, 'max_hold_seconds': 7200,
                                'trailing_type': 'breakeven'}}
    rows = [{'iteration': i, 'outcome': 'fail_fitness', 'yaml_content': yaml.safe_dump(strategy),
             'holdout': {'passed': True}} for i in range(1, 21)]
    last = IterationResult(iteration=20, outcome=IterationOutcome.FAIL_FITNESS)
    prompt = builder.build_request(iteration=21, history=[], last_result=last, previous_results=rows).messages[-1].content
    assert '| 12 |' not in prompt and '| 13 |' in prompt and '| 20 |' in prompt
    assert 'Warning: repeated exit style' in prompt
    assert 'different exit style than the last 2 iterations' in prompt
    rows[-1]['yaml_content'] = yaml.safe_dump({**strategy, 'exit_config': {**strategy['exit_config'], 'tp1_rr': 3}})
    prompt = builder.build_request(iteration=21, history=[], last_result=last, previous_results=rows).messages[-1].content
    assert 'Warning: repeated exit style' not in prompt
    rows[-1]['outcome'] = 'pass'
    prompt = builder.build_request(iteration=21, history=[], last_result=last, previous_results=rows).messages[-1].content
    assert 'may refine' not in prompt  # unknown historical gate evidence is not a pass
    rows[-1]['fitness_json'] = {'screening_evidence': {'activity_gate': {'verdict': 'candidate'},
                                                        'financial_prefilter': {'verdict': 'candidate'}}}
    prompt = builder.build_request(iteration=21, history=[], last_result=last, previous_results=rows).messages[-1].content
    assert 'may refine' in prompt


def test_cribado_live_and_persisted_rejection_tallies_match():
    run = LLMRunConfig(run_id='activity', date_from='2026-03-01', date_to='2026-03-12', fitness_targets={'min_trades': 10})
    config = DesignerConfig()
    config.features = replace(config.features, system_prompt_v2_v1=True)
    builder = PromptBuilder(run, config, indicator_registry=_RegistryFixture()._make_stub_registry())
    live, persisted = [], []
    for number, (trades, pf) in enumerate([(0, 0), (9, .8), (10, .8)], 1):
        metrics = {'total_trades': trades, 'profit_factor': pf,
                   'screening_evidence': {'entry_signal_count': trades, 'activity_gate': {'passed': trades >= 10}}}
        result = IterationResult(iteration=number, outcome=IterationOutcome.FAIL_FITNESS,
                                 backtest_metrics=metrics['screening_evidence'])
        result._rejection_metrics = metrics
        live.append(result)
        persisted.append({'outcome': 'fail_fitness', 'total_trades': trades, 'profit_factor': pf,
                          'filter_failures': '["screening_financial_prefilter(approximate)"]'})
    last = IterationResult(iteration=3, outcome=IterationOutcome.FAIL_FITNESS)
    prompts = [builder.build_request(iteration=4, history=[], last_result=last, previous_results=rows).messages[-1].content
               for rows in (live, persisted)]
    for prompt in prompts:
        for label in ('zero trades: 1', 'below activity floor: 1', 'PF<1: 1'):
            assert label in prompt
