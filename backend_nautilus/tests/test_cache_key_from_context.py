"""Tests for ``CacheKey.from_context`` factory (PR4, 2026-06-19).

Verifies that the new factory:
  T4.1 produces a CacheKey whose ``file_name()`` is byte-identical to the
       current inline construction with an EXPLICIT ``engine_order_hash``
       (the CLI's current style, ``scripts/build_cache_nautilus.py``).
  T4.2 produces a CacheKey whose ``file_name()`` is byte-identical to the
       current inline construction that OMITS ``engine_order_hash`` and
       relies on the dataclass ``default_factory`` (the facade's current
       style, ``backend_nautilus/backtest/nautilus_cache.py``), as long as
       the context's ``engine_order_hash`` matches the current canonical
       hash returned by ``_engine_order_hash()``.
  T4.3 always uses the EXPLICIT context value for ``engine_order_hash`` —
       it must never re-derive a default, even if the context carries a
       hash that differs from the current canonical ``_engine_order_hash()``
       (this is what makes the factory safe to call before/after an actor
       reorder without silently picking the wrong segment).

Design rationale (PR4, D2): unifies key construction so the facade and CLI
builders cannot drift in how they build a ``CacheKey`` from a resolved
``CacheContext``. Strictly additive — the existing ``engine_order_hash``
``default_factory`` field stays untouched for any pre-C3 call site that
still constructs ``CacheKey`` directly without going through this factory.
"""
from __future__ import annotations

from backend_nautilus.backtest.cache import CacheContext, CacheKey, _engine_order_hash

_DATE = "2026-03-10"


def _context(engine_order_hash: str) -> CacheContext:
    return CacheContext(
        symbol="BTCUSDT",
        code_hash="code_abc",
        actor_plan_hash="plan_xyz",
        execution_mode="compat_fixed_slippage",
        engine_order_hash=engine_order_hash,
    )


# ── T4.1 — matches CLI's current explicit-hash construction ──────────────────

def test_from_context_matches_explicit_engine_order_hash_construction():
    context = _context("aaaaaaaaaaaa0001")

    factory_key = CacheKey.from_context(context, date=_DATE)
    explicit_key = CacheKey(
        date=_DATE,
        symbol=context.symbol,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )

    assert factory_key.file_name() == explicit_key.file_name()
    assert factory_key == explicit_key


# ── T4.2 — matches facade's current default-factory construction ────────────

def test_from_context_matches_implicit_default_construction_when_canonical():
    canonical_hash = _engine_order_hash()
    context = _context(canonical_hash)

    factory_key = CacheKey.from_context(context, date=_DATE)
    implicit_key = CacheKey(
        date=_DATE,
        symbol=context.symbol,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
        # engine_order_hash omitted on purpose: relies on default_factory,
        # which resolves to the current canonical hash — the facade's
        # current (pre-PR4) inline construction style.
    )

    assert factory_key.file_name() == implicit_key.file_name()
    assert factory_key == implicit_key


# ── T4.3 — always uses the explicit context value, never re-derives ─────────

def test_from_context_uses_explicit_context_hash_not_recomputed_default():
    stale_hash = "deadbeefdeadbeef"
    context = _context(stale_hash)

    factory_key = CacheKey.from_context(context, date=_DATE)

    assert factory_key.engine_order_hash == stale_hash
    assert factory_key.engine_order_hash != _engine_order_hash()


# ── PR1 structural delegation tests ──────────────────────────────────────────
# These tests prove that NautilusCacheStorage._key_for routes through
# CacheKey.from_context rather than building CacheKey inline.  A plain
# output-equality check would not catch a future 4th inline site that
# accumulates the same fields by coincidence.

def test_key_for_delegates_to_from_context(monkeypatch):
    """_key_for MUST call CacheKey.from_context exactly once (structural spy)."""
    from unittest.mock import MagicMock, patch

    from backend_nautilus.backtest.nautilus_cache import NautilusCacheStorage
    import backend_nautilus.backtest.cache as _cache_mod

    canonical_hash = _engine_order_hash()
    expected_context_hash = canonical_hash  # resolve_nautilus_cache_context always returns canonical

    calls: list[tuple] = []

    original_from_context = CacheKey.from_context

    def spy_from_context(cls_or_context, *, date, **kwargs):
        # from_context is a classmethod — first arg is the class; called as
        # CacheKey.from_context(context, date=date) inside _key_for.
        # When patched at the class level via monkeypatch the first positional
        # arg IS the context (classmethod descriptor is bypassed).
        calls.append((cls_or_context, date))
        return original_from_context(cls_or_context, date=date, **kwargs)

    monkeypatch.setattr(_cache_mod.CacheKey, "from_context", classmethod(lambda cls, ctx, *, date: spy_from_context(ctx, date=date)))

    storage = NautilusCacheStorage()
    key = storage._key_for(_DATE)

    assert len(calls) == 1, f"Expected from_context called once, got {len(calls)} call(s)"
    _ctx_arg, date_arg = calls[0]
    assert date_arg == _DATE
    assert isinstance(key, CacheKey)


def test_key_for_file_name_byte_identical_before_and_after_swap():
    """file_name() output MUST be bit-exact whether built inline or via from_context."""
    from backend_nautilus.backtest.nautilus_cache import NautilusCacheStorage
    from backend_nautilus.backtest.cache import CacheContext, resolve_nautilus_cache_context

    storage = NautilusCacheStorage()
    key_via_key_for = storage._key_for(_DATE)

    # Replicate what from_context produces for the canonical context
    context = resolve_nautilus_cache_context()
    key_via_factory = CacheKey.from_context(context, date=_DATE)

    assert key_via_key_for.file_name() == key_via_factory.file_name(), (
        f"file_name mismatch: {key_via_key_for.file_name()!r} vs {key_via_factory.file_name()!r}"
    )
