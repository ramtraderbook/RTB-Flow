import importlib.util
import math
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest


def observer():
    spec = importlib.util.spec_from_file_location('observer', Path(__file__).with_name('registry_write_observer.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def adapter():
    class Adapter:
        def __init__(self):
            self._store = {}

        def set(self, key, value):
            if key == 'fail':
                raise ValueError('rejected')
            self._store[key] = value
            return 'ok'

        def set_snapshot(self, tf, snapshot):
            for key, field in fields(tf):
                self._store[key] = getattr(snapshot, field)
            return 'snapshot-ok'
    return Adapter


def fields(tf):
    return [(f'cvd_{tf}', 'cvd'), (f'cvd_percentile_{tf}', 'cvd_percentile'),
            (f'cvd_change_{tf}', 'cvd_change'), (f'cvd_direction_{tf}', 'cvd_direction'),
            (f'cvd_divergence_{tf}', 'cvd_divergence'),
            (f'cvd_divergence_{tf}_bars_ago', 'cvd_divergence_bars_ago'),
            (f'cvd_divergence_{tf}_strength', 'cvd_divergence_strength'),
            (f'cvd_divergence_hidden_{tf}', 'cvd_divergence_hidden'),
            (f'cvd_divergence_hidden_{tf}_bars_ago', 'cvd_divergence_hidden_bars_ago'),
            (f'cvd_divergence_hidden_{tf}_strength', 'cvd_divergence_hidden_strength'),
            (f'cvd_history_{tf}', 'cvd_history')]


def digest(writes):
    mod = observer()
    cls = adapter()
    mod.attach(cls)
    obj = cls()
    for key, value in writes:
        obj.set(key, value)
    return mod.report()


def test_plain_order_types_and_float_bits():
    base = digest([('a', 0.0), ('b', True)])
    assert base['total'] == 2
    assert len(base['sha256']) == 64
    for writes in [[('a', -0.0), ('b', True)], [('b', True), ('a', 0.0)],
                   [('a', 0.0), ('b', 1)]]:
        assert digest(writes)['sha256'] != base['sha256']
    nan1 = struct.unpack('>d', bytes.fromhex('7ff8000000000001'))[0]
    nan2 = struct.unpack('>d', bytes.fromhex('7ff8000000000002'))[0]
    assert math.isnan(nan1) and digest([('n', nan1)])['sha256'] != digest([('n', nan2)])['sha256']
    assert digest([('x', {'a': [None, (1, 'x')], 'b': 2})])['sha256'] != digest([('x', {'b': 2, 'a': [None, (1, 'x')]})])['sha256']


def test_snapshot_matches_ordered_plain_writes_and_history():
    mod = observer()
    cls = adapter()
    mod.attach(cls)
    obj = cls()
    values = {field: i for i, (_, field) in enumerate(fields('5m'))}
    values['cvd_history'] = [0.0, -0.0]
    assert obj.set_snapshot('5m', SimpleNamespace(**values)) == 'snapshot-ok'
    actual = mod.report()
    assert actual['total'] == 11
    assert actual['sha256'] == digest([(key, values[field]) for key, field in fields('5m')])['sha256']


def test_failed_set_does_not_record_and_preserves_return_and_error():
    mod = observer()
    cls = adapter()
    mod.attach(cls)
    obj = cls()
    assert obj.set('a', 3) == 'ok'
    with pytest.raises(ValueError, match='rejected'):
        obj.set('fail', 4)
    assert mod.report()['total'] == 1
    assert obj._store == {'a': 3}


def test_snapshot_assignment_order_and_overwrite_are_observed():
    def run(writes):
        mod = observer()
        cls = adapter()
        def snapshot(self, tf, values):
            for key, value in values:
                self._store[key] = value
        cls.set_snapshot = snapshot
        mod.attach(cls)
        obj = cls()
        obj.set_snapshot('5m', writes)
        return obj._store, mod.report()

    forward = [('a', 1), ('b', 2)]
    reverse = list(reversed(forward))
    first, first_report = run(forward)
    second, second_report = run(reverse)
    third, third_report = run([('a', 0), *forward])
    assert first == second == third == {'a': 1, 'b': 2}
    assert first_report == digest(forward)
    assert second_report == digest(reverse)
    assert first_report['sha256'] != second_report['sha256']
    assert third_report == digest([('a', 0), *forward])
    assert third_report['total'] == 3
    assert third_report['sha256'] != first_report['sha256']


def test_failed_snapshot_keeps_successful_prefix():
    mod = observer()
    cls = adapter()
    def snapshot(self, tf, values):
        self._store['a'] = 1
        self._store['b'] = 2
        raise ValueError('snapshot failed')
    cls.set_snapshot = snapshot
    mod.attach(cls)
    obj = cls()
    with pytest.raises(ValueError, match='snapshot failed'):
        obj.set_snapshot('5m', None)
    assert obj._store == {'a': 1, 'b': 2}
    assert mod.report() == digest([('a', 1), ('b', 2)])


def test_direct_mapping_operations_and_dict_bypass_rejection():
    mod = observer()
    cls = adapter()
    mod.attach(cls)
    obj = cls()
    obj._store.update({'a': 1, 'b': 2})
    obj._store['a'] = 3
    assert dict(obj._store) == {'a': 3, 'b': 2}
    assert obj._store.copy() == {'a': 3, 'b': 2}
    with pytest.raises(TypeError):
        dict.__setitem__(obj._store, 'c', 4)
    assert mod.report() == digest([('a', 1), ('b', 2), ('a', 3)])
    assert digest([('a', 1), ('b', 2)])['sha256'] == '9824dc89d20f219163d94ca3df325df65d4687a9da5e4d211cfd6d3c53fdcbea'


def test_unknown_type_rejected():
    with pytest.raises(TypeError):
        digest([('x', object())])
