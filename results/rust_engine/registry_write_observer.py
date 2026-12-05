"""Experimental process-local write trace; not a publication or timing oracle.

Load by path, call attach(RegistryAdapter) before constructing fresh adapters,
then report(). A zero total is not evidence. Python-level store assignments are
recorded after mutation; unsupported values raise TypeError and invalidate the
run. The mapping proxy rejects dict-specific C APIs, but cannot detect store
replacement or writes through retained references or arbitrary C extensions;
such runs are outside this probe. No checkpoint, Data publication or timing
claim is made. Framing and plain set digests are unchanged; snapshot digests now
represent actual writes, so earlier L60 hashes are not comparable evidence.
"""
import functools
import hashlib
from collections.abc import MutableMapping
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


class _ObservedStore(MutableMapping):
    """Mapping proxy: ordinary assignments and update go through one hook."""

    def __init__(self, store):
        self._data = store

    def __getitem__(self, key):
        return self._data[key]

    def __setitem__(self, key, value):
        self._data[key] = value
        _record(key, value)

    def __delitem__(self, key):
        del self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)

    def copy(self):
        return self._data.copy()


def attach(adapter_class):
    """Instrument fresh instances of this class in this process only."""
    if adapter_class in _attached:
        raise ValueError('adapter class already attached')
    original_init = adapter_class.__init__

    @functools.wraps(original_init)
    def observed_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        if type(self._store) is not dict or self._store:
            raise TypeError('observer requires a fresh empty plain dict store')
        self._store = _ObservedStore(self._store)

    adapter_class.__init__ = observed_init
    _attached.add(adapter_class)


def report():
    """Return the ordered framed stream digest and successful observed count."""
    return {'total': _total, 'sha256': _hash.hexdigest()}
