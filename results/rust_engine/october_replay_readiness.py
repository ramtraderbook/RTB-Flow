"""Opt-in, process-local research observer for the stock Nautilus entry evaluator.

Install around the existing Replay driver, before it constructs/runs the engine:
    with observe() as events:
        run_existing_replay()

Events retain original objects; consume them before mutating their values. A None
lookup means absent OR explicitly None: the stock adapter intentionally conflates
those cases. Skipped conditions have no event, not an inferred missing value.
This monkeypatch is for isolated, single-threaded research processes only.
"""
from contextlib import contextmanager
from contextvars import ContextVar

_active = False
_evaluation = ContextVar('readiness_evaluation', default=None)
_condition = ContextVar('readiness_condition', default=None)


@contextmanager
def observe():
    global _active
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.registry.bridge import RegistryBridge

    if _active:
        raise RuntimeError('readiness observer is already installed')
    evaluation_original = TriggerEvaluator.evaluate_strategy
    condition_original = TriggerEvaluator._evaluate_condition
    get_original = RegistryBridge.get
    events = []

    def evaluate(self, *args, **kwargs):
        strategy = args[0] if args else kwargs['strategy']
        now_ms = args[2] if len(args) > 2 else kwargs['now_ms']
        event = {'strategy': strategy.name, 'timestamp': now_ms, 'conditions': []}
        events.append(event)
        token = _evaluation.set((self, event))
        try:
            result = evaluation_original(self, *args, **kwargs)
            event['result'] = result
            return result
        except BaseException as exc:
            event['exception'] = exc
            raise
        finally:
            _evaluation.reset(token)

    def condition(self, *args, **kwargs):
        current = _evaluation.get()
        if current is None or current[0] is not self:
            return condition_original(self, *args, **kwargs)
        condition_value = args[0] if args else kwargs['condition']
        required = kwargs.get('is_required', args[2] if len(args) > 2 else True)
        event = {'condition': condition_value, 'required': required, 'lookups': []}
        current[1]['conditions'].append(event)
        token = _condition.set((self.registry, event))
        try:
            result = condition_original(self, *args, **kwargs)
            event['result'] = result
            return result
        except BaseException as exc:
            event['exception'] = exc
            raise
        finally:
            _condition.reset(token)

    def get(self, *args, **kwargs):
        value = get_original(self, *args, **kwargs)
        current = _condition.get()
        if current is not None and current[0] is self:
            module = args[0] if args else kwargs['module']
            key = args[1] if len(args) > 1 else kwargs['key']
            record = {'module': module, 'key': key,
                      'state': 'missing_or_none' if value is None else 'present'}
            if value is not None:
                record['value'] = value
            current[1]['lookups'].append(record)
        return value

    _active = True
    TriggerEvaluator.evaluate_strategy = evaluate
    TriggerEvaluator._evaluate_condition = condition
    RegistryBridge.get = get
    try:
        yield events
    finally:
        RegistryBridge.get = get_original
        TriggerEvaluator._evaluate_condition = condition_original
        TriggerEvaluator.evaluate_strategy = evaluation_original
        _active = False
