"""Synthetic continuation model over an already captured recipient tuple.

Unavailable is a promise of no effects; this model cannot enforce that promise.
It is not a publisher hook or a native ABI.
"""

from collections import namedtuple

UNAVAILABLE = object()
CALLED = object()
NO_CALLBACK = object()


class Capability(namedtuple('_Capability', 'capability_id handler continuation')):
    __slots__ = ()

    def __new__(cls, capability_id, handler, continuation):
        if type(capability_id) is not str or not capability_id:
            raise ValueError('capability ID must be a nonempty string')
        if not callable(handler) or not callable(continuation):
            raise TypeError('handler and continuation must be callable')
        return super().__new__(cls, capability_id, handler, continuation)


def dispatch(captured, message, capabilities=()):
    if type(captured) is not tuple:
        raise TypeError('captured subscriptions must be a tuple')
    capabilities = tuple(capabilities)
    ids = set()
    handlers = []  # keep strong references and compare identity, never user equality
    for capability in capabilities:
        if type(capability) is not Capability:
            raise TypeError('capability must be an exact Capability')
        if capability.capability_id in ids:
            raise ValueError('duplicate capability ID')
        if any(handler is capability.handler for handler in handlers):
            raise ValueError('duplicate handler')
        ids.add(capability.capability_id)
        handlers.append(capability.handler)
    for subscription in captured:
        handler = subscription.handler
        capability = next((c for c in capabilities if c.handler is handler), None)
        if capability is None:
            handler(message)
            continue
        result = capability.continuation(handler, message)
        if result is UNAVAILABLE:
            handler(message)
        elif result is not CALLED and result is not NO_CALLBACK:
            raise ValueError('invalid continuation outcome')
