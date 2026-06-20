"""WU3 (F3) — structurally-corrupt-but-readable snapshots payloads.

``_is_corrupt`` previously only checked that the pickle read back and that its
``key`` block could construct a ``CacheKey``. It never validated the
``snapshots`` payload structure. A gzip-readable pickle with a malformed
snapshots payload (wrong tuple arity, non-dict values) therefore passed the
guard, then crashed deep inside ``_build_day_cache`` when ``load()`` /
``load_strict()`` unpacked ``for ts, vals, meta in snapshots``.

The fix adds ``_validate_snapshot_payload_structure`` and wires it into
``_is_corrupt`` (detection), ``load`` (treat-as-miss), and ``load_strict``
(named contract error). These tests prove corrupt payloads are handled and —
critically — that valid (incl. minimal/legacy-shaped) payloads still load.
"""
from __future__ import annotations

import gzip
import pickle
from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import (
    CacheInvalidSnapshotError,
    CacheKey,
    CacheStorage,
    CACHE_SCHEMA_VERSION,
    CACHE_SOURCE_NAUTILUS_NATIVE,
)


def _key() -> CacheKey:
    return CacheKey(
        date="2026-03-15",
        symbol="BTCUSDT",
        code_hash="abc",
        actor_plan_hash="def",
        execution_mode="compat_fixed_slippage",
        engine_order_hash="ghi",
    )


def _raw_payload(snapshots, *, key: CacheKey):
    """Build the on-disk dict shape that save() writes, with a custom
    (possibly malformed) snapshots payload."""
    return {
        "schema_version": CACHE_SCHEMA_VERSION,
        "source": CACHE_SOURCE_NAUTILUS_NATIVE,
        "key": {
            "date": key.date,
            "symbol": key.symbol.upper(),
            "code_hash": key.code_hash,
            "actor_plan_hash": key.actor_plan_hash,
            "execution_mode": key.execution_mode,
            "engine_order_hash": key.engine_order_hash,
        },
        "metadata": {"warmup_days": 0},
        "snapshots": snapshots,
        "total_ticks": 10,
        "timeframes": ["5m"],
    }


def _write_raw(storage: CacheStorage, key: CacheKey, payload: dict) -> Path:
    path = storage._path_for(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(str(path), "wb") as f:
        pickle.dump(payload, f)
    return path


# Malformed snapshot payloads that must all be detected as corrupt.
_CORRUPT_PAYLOADS = {
    "two_tuple_arity": [(1_000, {"a": 1.0})],          # 2-tuple, missing meta
    "non_dict_values": [(1_000, "not_a_dict", {})],     # values not a dict
    "non_dict_meta": [(1_000, {"a": 1.0}, ["bad"])],    # meta not a dict
    "snapshots_not_list": {"oops": 1},                  # snapshots not a list
    "ts_not_numeric": [("not_a_ts", {"a": 1.0}, {})],   # timestamp not numeric
    "ts_is_bool": [(True, {"a": 1.0}, {})],             # bool is not a valid ts (isinstance(True, int))
    "ts_inf": [(float("inf"), {"a": 1.0}, {})],         # non-finite ts → int(ts) would OverflowError
    "ts_nan": [(float("nan"), {"a": 1.0}, {})],         # non-finite ts → int(ts) would ValueError
}


@pytest.mark.parametrize("kind", sorted(_CORRUPT_PAYLOADS))
def test_is_corrupt_detects_malformed_snapshots(tmp_path, kind):
    storage = CacheStorage(tmp_path)
    key = _key()
    path = _write_raw(storage, key, _raw_payload(_CORRUPT_PAYLOADS[kind], key=key))
    assert storage._is_corrupt(path) is True, f"{kind} must be detected as corrupt"


@pytest.mark.parametrize("kind", sorted(_CORRUPT_PAYLOADS))
def test_load_treats_corrupt_snapshots_as_miss(tmp_path, kind):
    storage = CacheStorage(tmp_path)
    key = _key()
    _write_raw(storage, key, _raw_payload(_CORRUPT_PAYLOADS[kind], key=key))
    # Must NOT raise — corrupt payload is a miss.
    assert storage.load(key) is None, f"{kind} must load as None (miss), not crash"


@pytest.mark.parametrize("kind", sorted(_CORRUPT_PAYLOADS))
def test_load_strict_raises_named_error_on_corrupt_snapshots(tmp_path, kind):
    storage = CacheStorage(tmp_path)
    key = _key()
    _write_raw(storage, key, _raw_payload(_CORRUPT_PAYLOADS[kind], key=key))
    with pytest.raises(CacheInvalidSnapshotError):
        storage.load_strict(key)


# ── non-regression: valid payloads must STILL load ───────────────────────────────

def test_valid_payload_still_loads(tmp_path):
    """A well-formed 3-tuple snapshots payload must load normally (the fix must
    not false-reject valid caches)."""
    storage = CacheStorage(tmp_path)
    key = _key()
    valid = [
        (1_000, {"ind_a": 1.0}, {"boundary": "5m_bar_close"}),
        (2_000, {"ind_a": 2.0}, {"boundary": "5m_bar_close"}),
    ]
    path = _write_raw(storage, key, _raw_payload(valid, key=key))

    assert storage._is_corrupt(path) is False
    day = storage.load(key)
    assert day is not None
    assert len(day.snapshots) == 2
    # load_strict must also succeed for a multi-snapshot day.
    strict_day = storage.load_strict(key)
    assert len(strict_day.snapshots) == 2


def test_empty_snapshots_list_is_valid_structure(tmp_path):
    """An empty snapshots list is a VALID structure (a day with no 5m bar
    closes) — it must not be flagged corrupt by the structure check."""
    storage = CacheStorage(tmp_path)
    key = _key()
    payload = _raw_payload([], key=key)
    payload["total_ticks"] = 0  # avoid the separate count-based _validate_snapshots rule
    path = _write_raw(storage, key, payload)

    assert storage._is_corrupt(path) is False
    # Structure validation alone must not raise on an empty list.
    storage._validate_snapshot_payload_structure(payload)
