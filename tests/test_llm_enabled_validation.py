"""Disabled LLM drafts must never reach screening."""
import json
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest
import yaml

from test_llm_nautilus_dispatch import _make_iterator
from backend.generator.llm_designer.models import IterationOutcome
from backend.llm.base import LLMResponse, LLMUsage

MESSAGE = ("El campo enabled de nivel superior deshabilita la estrategia. Devolvé una estrategia habilitada "
           "y válida; no un borrador deshabilitado. El campo anidado exit_config.trailing.enabled queda sin cambios, según las instrucciones.")
ABSENT = object()


def _draft(enabled):
    draft = {
        'name': 'test_strategy', 'direction': 'LONG', 'primary_timeframe': '5m',
        'required_conditions': [{'module': 'orderflow', 'indicator': 'delta_5m',
                                 'operator': '>', 'value': 0, 'description': 'trigger'}],
        'optional_min_required': 0, 'optional_conditions': [],
        'exit_config': {'tp1_close_pct': 100, 'max_hold_seconds': 14400, 'stop_loss': {'type': 'pct_from_entry', 'value': 0.4}},
    }
    if enabled is not ABSENT:
        draft['enabled'] = enabled
    return draft


@pytest.mark.asyncio
@pytest.mark.parametrize('structured', [False, True])
@pytest.mark.parametrize('enabled', [False, None, 0, '', True, ABSENT], ids=['false', 'null', 'zero', 'empty', 'true', 'absent'])
async def test_llm_enabled_validation_and_feedback(structured, enabled):
    iterator = _make_iterator(use_nautilus=True)
    iterator._cfg.features = replace(iterator._cfg.features, structured_strategy_draft_v1=structured)
    draft = _draft(enabled)
    if structured:
        answer = json.dumps(draft)
    else:
        plain = dict(draft)
        plain['optional_conditions'] = {'min_required': plain.pop('optional_min_required'), 'conditions': []}
        answer = yaml.safe_dump(plain, sort_keys=False)
    response = LLMResponse(content=answer, model='mock', provider='mock',
                           usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                           finish_reason='stop', raw_response={})
    iterator._provider.generate = AsyncMock(return_value=response)
    iterator._provider.count_tokens.return_value = 1
    iterator._persist_iteration = AsyncMock()
    iterator._persist_rejected = AsyncMock()
    iterator._storage.find_cross_run_match = AsyncMock(return_value=None)
    iterator._storage.upsert_llm_iteration_early = AsyncMock()
    iterator._validate_strategy = lambda *_args, **_kwargs: []
    iterator._run_semantic_validation_with_retry = AsyncMock(side_effect=lambda **kw: (kw['yaml_dict'], kw['result'], False))
    iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], 'test dispatch', None))
    with patch('backend.generator.llm_designer.structured_adapter.validate_round_trip'), \
         patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), \
         patch.object(iterator, '_detect_fire_rate_antipatterns', return_value=[]), \
         patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
        result = await iterator._run_iteration(1, None, 'data', 'results')
        if structured and enabled is not ABSENT and enabled is not False and not enabled:
            # The typed schema rejects non-booleans before the config guard.
            assert result.outcome == IterationOutcome.FAIL_VALIDATE
            assert iterator._persist_rejected.await_args.kwargs['rejection_layer'] == 'schema'
            iterator._eval_via_nautilus_subprocess.assert_not_awaited()
        elif enabled is not ABSENT and not enabled:
            assert result.outcome == IterationOutcome.FAIL_VALIDATE
            assert iterator._persist_rejected.await_args.kwargs['rejection_layer'] == 'config'
            assert result.error_msg == MESSAGE
            iterator._eval_via_nautilus_subprocess.assert_not_awaited()
            next_result = await iterator._run_iteration(2, result, 'data', 'results')
            assert MESSAGE in next_result.feedback_sent
            iterator._eval_via_nautilus_subprocess.assert_not_awaited()
        else:
            iterator._eval_via_nautilus_subprocess.assert_awaited_once()
