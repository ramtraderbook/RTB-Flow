"""RegistryAdapter.set_many must be indistinguishable from per-key set calls."""
import math

from backend_nautilus.registry.adapter import RegistryAdapter


def _values():
    shared = [1, 2]
    return {"a": 1.0, "b": None, "c": math.nan, "d": "UP", "e": shared, "f": {"x": 1}, "a2": -0.0}


def test_same_store_and_insertion_order_as_per_key_set():
    one, many = RegistryAdapter(), RegistryAdapter()
    for reg in (one, many):
        reg.set("pre", 5.0)
        reg.set("c", 7.0)
    for k, v in _values().items():
        one.set(k, v)
    many.set_many(_values())
    assert list(one._store) == list(many._store)
    assert repr(one._store) == repr(many._store)


def test_shares_the_same_objects_like_set():
    values = _values()
    reg = RegistryAdapter()
    reg.set_many(values)
    assert all(reg._store[k] is v for k, v in values.items())


def test_subclasses_overriding_set_still_see_every_call():
    class Spy(RegistryAdapter):
        def __init__(self):
            super().__init__()
            self.calls = []

        def set(self, key, value):
            self.calls.append(key)
            super().set(key, value)

    spy = Spy()
    spy.set_many(_values())
    assert spy.calls == list(_values())
    assert list(spy._store) == list(_values())
