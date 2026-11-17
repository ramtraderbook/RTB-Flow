"""Integración del crítico causal (M6) en el iterator, detrás de hypothesis_critic_v1."""
import json

import pytest

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.hypothesis_planner import PlannerResult
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import IterationOutcome, IterationResult
from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator


def _yaml(conditions):
    return {
        'name': 'critic_probe', 'direction': 'LONG',
        'required_conditions': conditions,
        'optional_conditions': {'min_required': 0, 'conditions': []},
        'exit_config': {'stop_loss': {'type': 'pct_from_entry', 'value': 0.4}, 'tp1_rr': 2.0},
    }


def _cond(op, value):
    return {'module': 'general', 'indicator': 'delta_5m', 'operator': op, 'value': value}


@pytest.mark.asyncio
async def test_critic_error_blocks_before_cribado(tmp_path):
    iterator, _, _, storage = setup_iterator(False, 'off', PlannerResult())
    iterator._cfg.features = GeneratorFeatures(hypothesis_critic_v1=True)
    result = IterationResult(iteration=1, outcome=IterationOutcome.PASS)
    blocked = await iterator._apply_hypothesis_critic(result, _yaml([_cond('>', 3), _cond('<=', 3)]), 1)
    assert blocked is True
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert result.error_msg == 'critic: incompatible_conditions'
    kwargs = storage.save_rejected_strategy.await_args.kwargs
    audit = json.loads(kwargs['audit_blob'])
    assert [issue['code'] for issue in audit['critic_issues'] if issue['severity'] == 'error'] == ['incompatible_conditions']
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()


@pytest.mark.asyncio
async def test_critic_warnings_do_not_block_and_are_audited(tmp_path):
    iterator, _, _, storage = setup_iterator(False, 'off', PlannerResult())
    iterator._cfg.features = GeneratorFeatures(hypothesis_critic_v1=True)
    result = IterationResult(iteration=1, outcome=IterationOutcome.PASS)
    blocked = await iterator._apply_hypothesis_critic(result, _yaml([_cond('>=', 3), _cond('<=', 3)]), 1)
    assert blocked is False
    assert result.outcome == IterationOutcome.PASS
    storage.save_rejected_strategy.assert_not_awaited()
    audit = json.loads(StrategyIterator._iteration_audit_blob(result))
    assert all(issue['severity'] != 'error' for issue in audit['critic_issues'])


@pytest.mark.asyncio
async def test_critic_off_never_runs(tmp_path, monkeypatch):
    iterator, provider, _, _ = setup_iterator(False, 'off', PlannerResult())
    calls = []

    async def _spy(*args, **kwargs):
        calls.append(args)
        return False

    monkeypatch.setattr(iterator, '_apply_hypothesis_critic', _spy)
    await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert calls == []


def test_audit_blob_unchanged_without_critic():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE, audit_blob='{"a": 1}')
    assert StrategyIterator._iteration_audit_blob(result) == '{"a": 1}'
