"""Experimental process-local write trace; not a publication or timing oracle.

Load by path, call attach(RegistryAdapter) once, then report(). A report with
zero total is not evidence. Unsupported values raise TypeError after the
original successful write, so discard that run. Snapshot observation assumes
the documented direct-write implementation and plain production values.
"""
import functools
import hashlib
import inspect
import struct

_hash = hashlib.sha256()
_total = 0
_attached = set()


def _frame(tag, payload):
    return tag + len(payload).to_bytes(8, 'big') + payload


def _encode(value, active=None):
    kind = type(value)
    if value is None:
        return _frame(b'n', b'')
    if kind is bool:
        return _frame(b'b', b'1' if value else b'0')
    if kind is int:
        return _frame(b'i', str(value).encode('ascii'))
    if kind is float:
        return _frame(b'f', struct.pack('>d', value))
    if kind is str:
        return _frame(b's', value.encode('utf-8', 'surrogatepass'))
    if kind not in (dict, list, tuple):
        raise TypeError(f'unsupported trace type: {kind.__name__}')
    if active is None:
        active = set()
    if id(value) in active:
        raise TypeError('cyclic trace value')
    active.add(id(value))
    try:
        if kind is dict:
            payload = b''.join(_encode(k, active) + _encode(v, active) for k, v in value.items())
            tag = b'd'
        else:
            payload = b''.join(_encode(item, active) for item in value)
            tag = b'l' if kind is list else b't'
        return _frame(tag, payload)
    finally:
        active.remove(id(value))


def _record(key, value):
    global _total
    encoded = _frame(b'w', _encode(key) + _encode(value))
    _hash.update(encoded)
    _total += 1


def attach(adapter_class):
    """Wrap the two documented writers on this class in this process only."""
    if adapter_class in _attached:
        raise ValueError('adapter class already attached')
    original_set = adapter_class.set
    original_snapshot = adapter_class.set_snapshot
    set_signature = inspect.signature(original_set)
    snapshot_signature = inspect.signature(original_snapshot)

    @functools.wraps(original_set)
    def observed_set(*args, **kwargs):
        result = original_set(*args, **kwargs)
        bound = set_signature.bind(*args, **kwargs)
        bound.apply_defaults()
        _record(bound.arguments['key'], bound.arguments['value'])
        return result

    @functools.wraps(original_snapshot)
    def observed_snapshot(*args, **kwargs):
        result = original_snapshot(*args, **kwargs)
        bound = snapshot_signature.bind(*args, **kwargs)
        bound.apply_defaults()
        obj = bound.arguments['self']
        tf = bound.arguments['tf']
        keys = (f'cvd_{tf}', f'cvd_percentile_{tf}', f'cvd_change_{tf}',
                f'cvd_direction_{tf}', f'cvd_divergence_{tf}',
                f'cvd_divergence_{tf}_bars_ago', f'cvd_divergence_{tf}_strength',
                f'cvd_divergence_hidden_{tf}', f'cvd_divergence_hidden_{tf}_bars_ago',
                f'cvd_divergence_hidden_{tf}_strength', f'cvd_history_{tf}')
        for key in keys:
            _record(key, obj._store[key])
        return result

    adapter_class.set = observed_set
    adapter_class.set_snapshot = observed_snapshot
    _attached.add(adapter_class)


def report():
    """Return the ordered framed stream digest and successful observed count."""
    return {'total': _total, 'sha256': _hash.hexdigest()}
