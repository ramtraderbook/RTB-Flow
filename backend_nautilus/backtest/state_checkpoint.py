"""Durable per-day state checkpoints for the Nautilus cache builder.

Spec: odd/tasks/cache-state-checkpoint.md (S1, S2, S3, S6).

Why this exists
---------------
The cache builder replays a chunk continuously (60 warmup days + N saved
days) with ONE engine and ONE set of actors. Until this module, every bit of
accumulated indicator state lived only in RAM: any interruption (RAM guard,
power loss, crash) threw the whole chunk away, warmup included. A checkpoint
written after every successfully replayed simulated day bounds that loss to
one day.

What is captured
----------------
Indicator state is plain Python: every actor is a Python subclass of the
Cython ``Actor``, so its own attributes live in ``actor.__dict__`` (the
calculators, histories, throttles, bar-type maps). The registry is an
in-memory dict. Bars are supplied from parquet per day, so no native
tick->bar aggregator carries state between days. We therefore pickle, in ONE
pickle stream (so shared references stay shared):

- ``actor.__dict__`` for every canonical actor, keyed by position + class name,
- ``BarSnapshotActor.__dict__``,
- the registry store (``RegistryAdapter._store``).

Objects that must NOT be duplicated or serialized are handled through
pickle's persistent-id protocol: the shared registry adapter, the actor
instances themselves (bound-method back-references) and the snapshot actor
are replaced by tokens and re-bound to the FRESH instances on restore.

What is NOT captured
--------------------
Nautilus engine internals (clock, timers, subscriptions, msgbus) and the
strategy. The builder recreates a fresh engine and fresh actors on resume;
the actors run their own ``on_start`` (bar types, subscriptions, seeding)
and ONLY THEN ``RestoreActor`` overwrites their Python state. Whether that
is sufficient is not assumed: it is proven by the round-trip test
(``backend_nautilus/tests/test_state_checkpoint_roundtrip.py``), which
compares interrupted+resumed artifacts against an uninterrupted build.

File format (fail-closed)
-------------------------
``RTBCKPT1`` magic, 4-byte big-endian header length, UTF-8 JSON header,
then the raw pickle bytes. The header carries the schema version, the build
context, the next-day index, the script counters and the SHA-256 + length
of the pickle bytes. ``read_checkpoint`` verifies magic, header, context
and SHA-256 BEFORE unpickling anything; any mismatch raises
``CheckpointRefused`` with the exact reason. Writing is temp + fsync +
``os.replace`` so a crash mid-write never leaves a half checkpoint in place
of a good one.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import pickle
import struct
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

CHECKPOINT_SCHEMA_VERSION = 1
_MAGIC = b"RTBCKPT1"
_HEADER_LEN_FMT = ">I"

_PID_REGISTRY = ("registry",)
_PID_SNAPPER = ("snapper",)


class CheckpointRefused(Exception):
    """A checkpoint cannot be used. ``reason`` is human-readable and exact."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class CheckpointContext:
    """Identity of the build a checkpoint belongs to. Any difference refuses it."""

    code_hash: str
    actor_plan_hash: str
    execution_mode: str
    engine_order_hash: str
    symbol: str
    chunk_start_day: str
    chunk_end_day: str
    chunk_days: tuple[str, ...]
    chunk_warmup_count: int
    save_from: str
    cache_dir: str
    data_dir: str = ""  # JD-A-002: input root is part of the identity

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["chunk_days"] = list(self.chunk_days)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CheckpointContext":
        return cls(
            code_hash=str(d["code_hash"]),
            actor_plan_hash=str(d["actor_plan_hash"]),
            execution_mode=str(d["execution_mode"]),
            engine_order_hash=str(d["engine_order_hash"]),
            symbol=str(d["symbol"]),
            chunk_start_day=str(d["chunk_start_day"]),
            chunk_end_day=str(d["chunk_end_day"]),
            chunk_days=tuple(str(x) for x in d["chunk_days"]),
            chunk_warmup_count=int(d["chunk_warmup_count"]),
            save_from=str(d["save_from"]),
            cache_dir=str(d["cache_dir"]),
            data_dir=str(d.get("data_dir", "")),
        )


@dataclass(frozen=True)
class Checkpoint:
    """A verified, not-yet-restored checkpoint."""

    context: CheckpointContext
    next_day_index: int
    counters: dict[str, Any]
    state: bytes
    created_utc: str
    actor_names: tuple[str, ...]
    input_fingerprint: str = ""


# ──────────────────────────────────────────────────────────────────────────
# State capture / restore
# ──────────────────────────────────────────────────────────────────────────

def actor_names(actors: list[Any]) -> tuple[str, ...]:
    """Stable keys include the native slot when several actors share a class."""
    return tuple(
        f"{i:02d}:{type(a).__name__}"
        + (f":{a._native_slot}" if type(a).__name__ == "NativeEngineActor" else "")
        for i, a in enumerate(actors)
    )


class _ConstFactory:
    """Picklable stand-in for ``defaultdict(lambda: <literal>)`` factories.

    The calculators build footprints/profiles as ``defaultdict(lambda:
    {"vol": 0.0, ...})``. A lambda cannot be pickled, but one that captures
    nothing (no closure, no free variables) and returns a fresh plain literal
    is behaviourally identical to returning a deep copy of one sample value.
    Anything else is refused at capture time (never silently approximated).
    """

    __slots__ = ("sample",)

    def __init__(self, sample: Any) -> None:
        self.sample = sample

    def __call__(self) -> Any:
        return copy.deepcopy(self.sample)

    def __reduce__(self) -> tuple:
        return (_ConstFactory, (self.sample,))


_PLAIN_SAMPLE_TYPES = (dict, list, set, tuple, float, int, str, bool, type(None))


def _rebuild_defaultdict(factory: Any, items: list[tuple[Any, Any]]) -> defaultdict:
    d: defaultdict = defaultdict(factory)
    d.update(items)
    return d


def _is_pure_literal_lambda(fn: Any) -> bool:
    code = getattr(fn, "__code__", None)
    return (
        callable(fn)
        and code is not None
        and getattr(fn, "__closure__", None) is None
        and not code.co_freevars
        and code.co_argcount == 0
        and getattr(fn, "__defaults__", None) is None
    )


class _Pickler(pickle.Pickler):
    def __init__(self, buf: io.BytesIO, *, registry: Any, actors: list[Any], snapper: Any) -> None:
        super().__init__(buf, protocol=pickle.HIGHEST_PROTOCOL)
        self._registry_id = id(registry)
        self._snapper_id = id(snapper)
        self._actor_ids = {id(a): name for a, name in zip(actors, actor_names(actors))}

    def reducer_override(self, obj: Any) -> Any:  # noqa: D401 — pickle protocol
        if type(obj) is defaultdict and obj.default_factory is not None:
            factory = obj.default_factory
            if getattr(factory, "__name__", "") == "<lambda>" or getattr(factory, "__qualname__", "").find("<locals>") >= 0:
                if not _is_pure_literal_lambda(factory):
                    raise CheckpointRefused(
                        "cannot checkpoint a defaultdict whose factory captures state: "
                        f"{getattr(factory, '__qualname__', factory)!r}"
                    )
                sample = factory()
                if not isinstance(sample, _PLAIN_SAMPLE_TYPES):
                    raise CheckpointRefused(
                        "cannot checkpoint a defaultdict factory returning a non-literal value: "
                        f"{type(sample).__name__} from {getattr(factory, '__qualname__', factory)!r}"
                    )
                return (_rebuild_defaultdict, (_ConstFactory(sample), list(obj.items())))
        return NotImplemented

    def persistent_id(self, obj: Any) -> Any:  # noqa: D401 — pickle protocol
        oid = id(obj)
        if oid == self._registry_id:
            return _PID_REGISTRY
        if oid == self._snapper_id:
            return _PID_SNAPPER
        name = self._actor_ids.get(oid)
        if name is not None:
            return ("actor", name)
        return None


class _Unpickler(pickle.Unpickler):
    def __init__(self, buf: io.BytesIO, *, registry: Any, actors: list[Any], snapper: Any) -> None:
        super().__init__(buf)
        self._registry = registry
        self._snapper = snapper
        self._actors = dict(zip(actor_names(actors), actors))

    def persistent_load(self, pid: Any) -> Any:  # noqa: D401 — pickle protocol
        if pid == _PID_REGISTRY:
            return self._registry
        if pid == _PID_SNAPPER:
            return self._snapper
        if isinstance(pid, tuple) and len(pid) == 2 and pid[0] == "actor":
            try:
                return self._actors[pid[1]]
            except KeyError:
                raise CheckpointRefused(f"checkpoint references unknown actor {pid[1]!r}") from None
        raise CheckpointRefused(f"unknown persistent id in checkpoint: {pid!r}")


def capture_state(actors: list[Any], registry: Any, snapper: Any, *, bar_carry: Any = None) -> bytes:
    """Serialize the Python state of actors + snapper + registry store (one stream)."""
    payload = {
        "actors": {name: dict(vars(a)) for a, name in zip(actors, actor_names(actors))},
        # The snapper's only per-day state is `snapshots`, which replay_one_day
        # clears BEFORE each run (and before RestoreActor.on_start fires on the
        # resumed day). Restoring it would re-append the previous day's rows,
        # so it is excluded from the checkpoint by design.
        "snapper": {k: v for k, v in vars(snapper).items() if k != "snapshots"},
        "registry_store": dict(registry._store),
        "bar_carry": None if bar_carry is None else {"last": dict(bar_carry.last), "pending": dict(bar_carry.pending)},
    }
    buf = io.BytesIO()
    _Pickler(buf, registry=registry, actors=actors, snapper=snapper).dump(payload)
    return buf.getvalue()


def restore_bar_carry(state: bytes, actors: list[Any], registry: Any, snapper: Any, *, bar_carry: Any) -> None:
    """Restore bar carry before the resumed day's data is generated."""
    payload = _Unpickler(io.BytesIO(state), registry=registry, actors=actors, snapper=snapper).load()
    saved = payload.get("bar_carry")
    if not isinstance(saved, dict) or not isinstance(saved.get("last"), dict) or not isinstance(saved.get("pending"), dict):
        raise CheckpointRefused("checkpoint missing bar carry")
    bar_carry.last = saved["last"]
    bar_carry.pending = saved["pending"]


def restore_state(state: bytes, actors: list[Any], registry: Any, snapper: Any, *, expected_actor_names: tuple[str, ...]) -> None:
    """Overwrite the FRESH actors'/snapper's Python state and the registry store.

    Must run AFTER the actors' own ``on_start`` (seeding) — see ``RestoreActor``.
    Refuses (without touching anything) if the fresh actor set differs.
    """
    fresh = actor_names(actors)
    if fresh != tuple(expected_actor_names):
        raise CheckpointRefused(
            "actor set differs from checkpoint: "
            f"checkpoint={list(expected_actor_names)} current={list(fresh)}"
        )
    payload = _Unpickler(io.BytesIO(state), registry=registry, actors=actors, snapper=snapper).load()
    for a, name in zip(actors, fresh):
        vars(a).update(payload["actors"][name])
    vars(snapper).update(payload["snapper"])
    registry._store.clear()
    registry._store.update(payload["registry_store"])


# ──────────────────────────────────────────────────────────────────────────
# File format
# ──────────────────────────────────────────────────────────────────────────

def _canonical_header_bytes(header: dict[str, Any]) -> bytes:
    """Deterministic header serialization used by the integrity digest."""
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _integrity_digest(header_without_digest: dict[str, Any], state: bytes) -> str:
    """JD-A-003: the digest binds the WHOLE header (progress, counters, context,
    fingerprint) to the state bytes, so a flipped header byte is refused."""
    return hashlib.sha256(_canonical_header_bytes(header_without_digest) + state).hexdigest()


def write_checkpoint(
    path: Path,
    *,
    context: CheckpointContext,
    next_day_index: int,
    counters: dict[str, Any],
    state: bytes,
    actor_names_: tuple[str, ...],
    input_fingerprint: str = "",
) -> None:
    """Atomic write: temp file in the same directory, fsync, ``os.replace``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    header: dict[str, Any] = {
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "created_utc": datetime.now(timezone.utc).isoformat(),  # wall-clock-ok: operator metadata in the checkpoint header, never read by indicators or the replay
        "context": context.to_dict(),
        "next_day_index": next_day_index,
        "counters": counters,
        "actor_names": list(actor_names_),
        "input_fingerprint": str(input_fingerprint),
        "state_sha256": hashlib.sha256(state).hexdigest(),
        "state_len": len(state),
    }
    header["integrity_sha256"] = _integrity_digest(header, state)
    header_bytes = _canonical_header_bytes(header)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(_MAGIC)
        f.write(struct.pack(_HEADER_LEN_FMT, len(header_bytes)))
        f.write(header_bytes)
        f.write(state)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


_COUNTER_LIST_FIELDS = frozenset({"errors", "warmup_days_missing_parquet"})


def _is_int(value: Any) -> bool:
    return type(value) is int  # bool is deliberately excluded


def _validate_header_shape(header: Any) -> dict[str, Any]:
    """Every malformed shape becomes CheckpointRefused (never AttributeError/KeyError/...)."""
    if not isinstance(header, dict):
        raise CheckpointRefused("corrupt checkpoint header: expected a JSON object")
    required = {
        "schema_version": _is_int,
        "created_utc": lambda v: isinstance(v, str),
        "context": lambda v: isinstance(v, dict),
        "next_day_index": _is_int,
        "counters": lambda v: isinstance(v, dict),
        "actor_names": lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v),
        "input_fingerprint": lambda v: isinstance(v, str),
        "state_sha256": lambda v: isinstance(v, str),
        "state_len": lambda v: _is_int(v) and v >= 0,
        "integrity_sha256": lambda v: isinstance(v, str),
    }
    for key, ok in required.items():
        if key not in header:
            raise CheckpointRefused(f"corrupt checkpoint header: missing field {key!r}")
        if not ok(header[key]):
            raise CheckpointRefused(f"corrupt checkpoint header: invalid field {key!r}")
    for key, value in header["counters"].items():
        if not isinstance(key, str):
            raise CheckpointRefused("corrupt checkpoint header: invalid counters")
        if key in _COUNTER_LIST_FIELDS:
            if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                raise CheckpointRefused(f"corrupt checkpoint header: invalid counter {key!r}")
        elif not _is_int(value) or value < 0:
            raise CheckpointRefused(f"corrupt checkpoint header: invalid counter {key!r}")
    return header


def read_checkpoint(path: Path, *, expected_context: CheckpointContext) -> Checkpoint:
    """Verify magic, header shape, context, lengths, state SHA-256, the header+state
    integrity digest and the progress range; never unpickles here."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CheckpointRefused(f"cannot read checkpoint {path}: {exc}") from exc
    if len(raw) < len(_MAGIC) + 4 or raw[: len(_MAGIC)] != _MAGIC:
        raise CheckpointRefused("not a checkpoint file (bad magic)")
    (hlen,) = struct.unpack(_HEADER_LEN_FMT, raw[len(_MAGIC): len(_MAGIC) + 4])
    hstart = len(_MAGIC) + 4
    if len(raw) < hstart + hlen:
        raise CheckpointRefused("truncated checkpoint (header incomplete)")
    try:
        parsed = json.loads(raw[hstart: hstart + hlen].decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise CheckpointRefused(f"corrupt checkpoint header: {exc}") from exc
    if isinstance(parsed, dict) and parsed.get("schema_version") != CHECKPOINT_SCHEMA_VERSION:
        raise CheckpointRefused(
            f"checkpoint schema_version {parsed.get('schema_version')!r} != {CHECKPOINT_SCHEMA_VERSION}"
        )
    header = _validate_header_shape(parsed)
    try:
        stored = CheckpointContext.from_dict(header["context"])
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise CheckpointRefused(f"corrupt checkpoint context: {exc}") from exc
    if stored != expected_context:
        diffs = [
            f"{k}: checkpoint={getattr(stored, k)!r} current={getattr(expected_context, k)!r}"
            for k in stored.to_dict()
            if getattr(stored, k) != getattr(expected_context, k)
        ]
        raise CheckpointRefused("context mismatch — " + "; ".join(diffs))
    state = raw[hstart + hlen:]
    if len(state) != header["state_len"]:
        raise CheckpointRefused(
            f"truncated checkpoint (state {len(state)} bytes, header says {header['state_len']})"
        )
    if hashlib.sha256(state).hexdigest() != header["state_sha256"]:
        raise CheckpointRefused("state SHA-256 mismatch (corrupt checkpoint)")
    without_digest = {k: v for k, v in header.items() if k != "integrity_sha256"}
    if _integrity_digest(without_digest, state) != header["integrity_sha256"]:
        raise CheckpointRefused("checkpoint integrity SHA-256 mismatch (header or state tampered)")
    index = header["next_day_index"]
    if not 1 <= index <= len(expected_context.chunk_days):
        raise CheckpointRefused(
            f"invalid next_day_index {index!r} (chunk has {len(expected_context.chunk_days)} days)"
        )
    return Checkpoint(
        context=stored,
        next_day_index=index,
        counters=dict(header["counters"]),
        state=state,
        created_utc=header["created_utc"],
        actor_names=tuple(header["actor_names"]),
        input_fingerprint=header["input_fingerprint"],
    )


def quarantine_checkpoint(path: Path) -> Path:
    """Rename a refused checkpoint to ``<name>.stale`` (never deletes it)."""
    path = Path(path)
    target = path.with_name(path.name + ".stale")
    if target.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")  # wall-clock-ok: unique .stale filename for a refused checkpoint, never read by the replay
        target = path.with_name(f"{path.name}.{stamp}.stale")
    os.replace(path, target)
    return target


# ──────────────────────────────────────────────────────────────────────────
# Restore hook — additive actor, registered LAST so its on_start runs after
# every canonical actor has seeded itself.
# ──────────────────────────────────────────────────────────────────────────

try:  # nautilus_trader is optional at import time (sys-python test collection)
    from nautilus_trader.common.actor import Actor as _NautilusActor
except Exception:  # pragma: no cover — only hit without nautilus installed
    _NautilusActor = object  # type: ignore[assignment,misc]


class RestoreActor(_NautilusActor):  # type: ignore[misc,valid-type]
    """Subscribes to nothing. On start, applies the pending restore (if any).

    Always added to the engine (restore_fn=None on a fresh chunk) so fresh and
    resumed builds share one code path. It is additive like BarSnapshotActor
    and is NOT part of FULL_ACTOR_ORDER, so the cache key is unchanged.
    """

    def __init__(self, restore_fn: Callable[[], None] | None = None) -> None:
        super().__init__()
        self._restore_fn = restore_fn
        self.restored = False

    def on_start(self) -> None:
        if self._restore_fn is not None:
            self._restore_fn()
            self.restored = True
