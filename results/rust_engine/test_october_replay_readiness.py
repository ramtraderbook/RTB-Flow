from types import SimpleNamespace as NS

import pytest

from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
from backend_nautilus.registry.bridge import RegistryBridge
from results.rust_engine.october_replay_readiness import observe


class Adapter:
    def __init__(self):
        self.values = {'false': False, 'zero': 0}
        self.calls = []

    def get(self, key):
        self.calls.append(key)
        return self.values.get(key)


def condition(key):
    return NS(module='general', indicator=key, timeframe=None, operator='==', value=True, description=key)


def strategy():
    return NS(name='probe', direction='LONG', allowed_market_modes=['RANGE'],
              required_conditions=[condition('absent'), condition('false')],
              optional_conditions=NS(min_required=1, conditions=[condition('zero')]),
              stop_loss=None, take_profit=None, take_profit_2=None, position_size=None)


def context(valid=True):
    return NS(is_valid=lambda now: valid, is_stale=lambda now: False,
              allows_direction=lambda direction: True, market_mode='RANGE',
              evaluated_at=0, valid_until=1000)


def test_observes_original_order_and_values():
    adapter = Adapter()
    evaluator = TriggerEvaluator(RegistryBridge(adapter, mode='precise'))
    expected = evaluator.evaluate_strategy(strategy(), context(), 42)
    original_calls = adapter.calls[:]
    adapter.calls.clear()
    with observe() as events:
        result = evaluator.evaluate_strategy(strategy(), context(), 42)
    assert result == expected
    assert adapter.calls == original_calls
    event = events[0]
    assert event['timestamp'] == 42 and event['strategy'] == 'probe'
    assert event['result'] is result
    assert [(x['required'], x['lookups'][0]['state'], x['lookups'][0].get('value')) for x in event['conditions']] == [
        (True, 'missing_or_none', None), (True, 'present', False), (False, 'present', 0)]
    assert [type(x['lookups'][0].get('value')) for x in event['conditions'][1:]] == [bool, int]
    assert [x['result'] for x in event['conditions']] == [False, False, False]


def test_skipped_and_cleanup_on_caller_error():
    adapter = Adapter()
    evaluator = TriggerEvaluator(RegistryBridge(adapter, mode='precise'))
    before = (TriggerEvaluator.evaluate_strategy, TriggerEvaluator._evaluate_condition, RegistryBridge.get)
    with pytest.raises(RuntimeError, match='caller'):
        with observe() as events:
            result = evaluator.evaluate_strategy(strategy(), context(False), 42)
            assert result.signal == 'HOLD'
            assert events[0]['conditions'] == []
            raise RuntimeError('caller')
    assert before == (TriggerEvaluator.evaluate_strategy, TriggerEvaluator._evaluate_condition, RegistryBridge.get)
    assert not adapter.calls


def test_original_exception_identity_and_cleanup():
    adapter = Adapter()
    error = RuntimeError('lookup')
    def fail(key):
        raise error
    adapter.get = fail
    evaluator = TriggerEvaluator(RegistryBridge(adapter, mode='precise'))
    before = RegistryBridge.get
    with observe() as events:
        with pytest.raises(RuntimeError) as caught:
            evaluator.evaluate_strategy(strategy(), context(), 42)
        assert caught.value is error
    assert RegistryBridge.get is before
    assert events[0]['exception'] is error
    assert events[0]['conditions'][0]['exception'] is error
