"""In-process instrumentation for the canonical indicator actor plan.

This module is test-only: it does not change the production actor classes on disk.
"""
from __future__ import annotations

import functools
import hashlib
import json
import math
import struct
from contextlib import contextmanager


def canonical(value):
    """Encode supported values without relying on object identity or float JSON."""
    if value is None:
        return ["none"]
    if isinstance(value, bool):
        return ["bool", value]
    if isinstance(value, int):
        return ["int", str(value)]
    if isinstance(value, float):
        # Preserve existing golden digests for non-NaNs; repr is injective there.
        if math.isnan(value):
            return ["float", "nan:" + struct.pack(">d", value).hex()]
        return ["float", repr(value)]
    if isinstance(value, str):
        return ["str", value]
    if isinstance(value, (list, tuple)):
        return [type(value).__name__, [canonical(v) for v in value]]
    if isinstance(value, dict):
        return ["dict", [[canonical(k), canonical(v)] for k, v in value.items()]]
    if hasattr(value, "__dict__"):
        fields = dict(vars(value))
        for name in ("ts_event", "ts_init"):
            try:
                fields[name] = getattr(value, name)
            except (AttributeError, NotImplementedError):
                pass
        return ["object", type(value).__module__ + "." + type(value).__qualname__, canonical(fields)]
    raise TypeError(f"unsupported oracle value: {type(value).__module__}.{type(value).__qualname__}")


class RecordingDict(dict):
    def __init__(self, source, recorder):
        super().__init__(source)
        self.recorder = recorder

    def __setitem__(self, key, value):
        self.recorder.write("registry", key, value)
        super().__setitem__(key, value)

    def update(self, *args, **kwargs):
        for key, value in dict(*args, **kwargs).items():
            self[key] = value

    def clear(self):
        self.recorder.write("registry", "<clear>", None)
        super().clear()


class Recorder:
    def __init__(self, *, joint=False):
        self.active = None
        self._joint = joint
        self._joint_digest = bytes(32)
        self._joint_counts = {"registry": 0, "publish_data": 0}
        self.entries = {}
        self.registry_writes = 0
        self.unattributed_registry_writes = 0
        self.registry_writes_by_actor = {}
        self._patched = []
        self._global_digest = bytes(32)
        self._global_count = 0

    def patch(self, cls, name, replacement):
        own = name in cls.__dict__
        original = getattr(cls, name)
        self._patched.append((cls, name, original, own))
        setattr(cls, name, replacement)

    def close(self):
        for cls, name, original, own in reversed(self._patched):
            if own:
                setattr(cls, name, original)
            else:
                delattr(cls, name)
        self._patched.clear()

    @contextmanager
    def callback(self, actor, kind, timestamp):
        previous = self.active
        self.active = (actor, kind, timestamp)
        try:
            yield
        finally:
            self.active = previous

    def write(self, channel, key, value):
        if channel == "registry":
            self.registry_writes += 1
            if self.active is None:
                self.unattributed_registry_writes += 1
            else:
                actor = self.active[0]
                self.registry_writes_by_actor[actor] = self.registry_writes_by_actor.get(actor, 0) + 1
        if self.active is None:
            raise RuntimeError(f"unattributed oracle write: {channel} {key}")
        actor, kind, timestamp = self.active
        if channel == "registry":
            self._global_count += 1
            raw = json.dumps([self._global_count, actor, canonical(key), canonical(value)], ensure_ascii=True, separators=(",", ":")).encode("utf-8")
            self._global_digest = hashlib.sha256(self._global_digest + len(raw).to_bytes(8, "big") + raw).digest()
        entry = self.entries.setdefault(actor, {"writes": 0, "callbacks": {}, "digest": bytes(32), "checkpoints": []})
        payload = json.dumps([timestamp, kind, channel, canonical(key), canonical(value)], ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        if self._joint and channel in self._joint_counts:
            self._joint_counts[channel] += 1
            joint_payload = json.dumps([actor, timestamp, kind, channel, canonical(key), canonical(value)], ensure_ascii=True, separators=(",", ":")).encode("utf-8")
            self._joint_digest = hashlib.sha256(self._joint_digest + len(joint_payload).to_bytes(8, "big") + joint_payload).digest()
        entry["digest"] = hashlib.sha256(entry["digest"] + len(payload).to_bytes(8, "big") + payload).digest()
        entry["writes"] += 1
        entry["callbacks"][kind] = entry["callbacks"].get(kind, 0) + 1
        if entry["writes"] % 10000 == 0:
            entry["checkpoints"].append({"write": entry["writes"], "sha256": entry["digest"].hex()})

    def install_registry(self):
        from backend_nautilus.registry.adapter import RegistryAdapter
        original = RegistryAdapter.__init__
        recorder = self
        @functools.wraps(original)
        def init(registry, *args, **kwargs):
            original(registry, *args, **kwargs)
            registry._store = RecordingDict(registry._store, recorder)
        self.patch(RegistryAdapter, "__init__", init)

    def instrument_actors(self, actors):
        recorder = self
        instrumented = set()
        for actor in actors:
            cls = type(actor)
            if cls in instrumented:
                continue
            instrumented.add(cls)
            for name in dir(cls):
                if not (name.startswith("on_") or name.startswith("_on_")) or name not in cls.__dict__:
                    continue
                original = getattr(cls, name)
                if not callable(original):
                    continue
                def make_callback(fn, callback_kind):
                    @functools.wraps(fn)
                    def wrapped(instance, *args, **kwargs):
                        timestamp = int(instance.clock.timestamp_ns())
                        from backend_nautilus.backtest.engine_runner import _canonical_actor_name
                        with recorder.callback(_canonical_actor_name(instance), callback_kind, timestamp):
                            return fn(instance, *args, **kwargs)
                    return wrapped
                self.patch(cls, name, make_callback(original, name))
            original_publish = cls.publish_data
            while getattr(original_publish, "_oracle_publish_wrapper", False):
                original_publish = original_publish.__wrapped__
            def make_publish(fn):
                @functools.wraps(fn)
                def publish(instance, data_type, data, *args, **kwargs):
                    data_cls = data_type.type
                    descriptor = [data_cls.__module__ + "." + data_cls.__qualname__, data_type.metadata]
                    recorder.write("publish_data", descriptor, data)
                    return fn(instance, data_type, data, *args, **kwargs)
                publish._oracle_publish_wrapper = True
                return publish
            self.patch(cls, "publish_data", make_publish(original_publish))

    def joint_results(self):
        if not self._joint:
            raise RuntimeError("joint recording is disabled")
        return {**self._joint_counts, "sha256": self._joint_digest.hex()}

    def global_results(self):
        return {"writes": self._global_count, "sha256": self._global_digest.hex()}

    def coverage(self, actor_names):
        names = list(actor_names) + ["restore", "engine"]
        if len(set(names)) != len(names):
            raise RuntimeError("duplicate actor attribution")
        unexpected = set(self.registry_writes_by_actor) - set(names)
        if unexpected:
            raise RuntimeError(f"unexpected registry attribution: {sorted(unexpected)}")
        counts = {name: self.registry_writes_by_actor.get(name, 0) for name in names}
        attributed = sum(counts.values())
        if self.unattributed_registry_writes or attributed != self.registry_writes:
            raise RuntimeError("registry coverage mismatch")
        return {"registry_writes": self.registry_writes,
                "attributed_registry_writes": attributed,
                "unattributed_registry_writes": self.unattributed_registry_writes,
                "registry_writes_by_actor": counts}

    def results(self, actor_names):
        result = {}
        for name in list(actor_names) + (["restore"] if "restore" in self.entries else []):
            entry = self.entries.get(name)
            result[name] = {"writes": entry["writes"], "callback_writes": entry["callbacks"], "sha256": entry["digest"].hex(), "checkpoints": entry["checkpoints"]} if entry else {"writes": 0, "callback_writes": {}, "sha256": bytes(32).hex(), "checkpoints": []}
        return result
