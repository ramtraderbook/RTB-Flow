from dataclasses import replace

from backend.generator.llm_designer.models import DesignerConfig, IterationResult, IterationOutcome
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig
from types import SimpleNamespace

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
