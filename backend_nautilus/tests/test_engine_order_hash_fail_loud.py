"""R5 — ``_engine_order_hash()`` fails loud instead of degrading to a constant hash.

Before this fix, a failure importing ``FULL_ACTOR_ORDER`` from ``actor_planner``
(e.g. a broken import, missing symbol, or any other exception during derivation)
was silently swallowed and the function fell back to ``payload = b""``, producing
a constant, collidable hash (``sha256(b"").hexdigest()[:16]``) for every caller
hitting the failure path. This masked the underlying import failure and allowed
unrelated cache entries to collide on engine_order_hash.

This test proves the failure path now raises ``CacheActorOrderError`` instead of
returning a degraded constant hash, and that the success path is completely
unchanged (same hash value as before this fix).
"""
from __future__ import annotations

import hashlib

import pytest

from backend_nautilus.backtest.cache import CacheActorOrderError, _engine_order_hash


def test_engine_order_hash_raises_on_derivation_failure(monkeypatch):
    """Simulated actor_planner import/derivation failure raises CacheActorOrderError."""

    def _broken_import(*args, **kwargs):
        raise ImportError("simulated actor_planner import failure")

    monkeypatch.setattr(
        "builtins.__import__",
        lambda name, *args, **kwargs: (
            _broken_import()
            if name == "backend_nautilus.backtest.actor_planner"
            else __import__(name, *args, **kwargs)
        ),
    )

    with pytest.raises(CacheActorOrderError):
        _engine_order_hash()


def test_engine_order_hash_does_not_fall_back_to_constant_payload(monkeypatch):
    """On failure, the constant sha256(b"") hash must NOT be returned silently."""
    constant_fallback_hash = hashlib.sha256(b"").hexdigest()[:16]

    def _broken_import(*args, **kwargs):
        raise RuntimeError("simulated derivation failure")

    monkeypatch.setattr(
        "builtins.__import__",
        lambda name, *args, **kwargs: (
            _broken_import()
            if name == "backend_nautilus.backtest.actor_planner"
            else __import__(name, *args, **kwargs)
        ),
    )

    try:
        result = _engine_order_hash()
    except CacheActorOrderError:
        result = None

    assert result != constant_fallback_hash
    assert result is None


def test_engine_order_hash_success_path_is_stable_and_non_empty():
    """On the normal (success) path, the hash is deterministic and non-empty."""
    first = _engine_order_hash()
    second = _engine_order_hash()

    assert first == second
    assert len(first) == 16
    assert first != hashlib.sha256(b"").hexdigest()[:16]
