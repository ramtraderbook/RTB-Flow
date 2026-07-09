"""G1 — stale None carryover regression test.

``_feed_snapshot`` used to SKIP ``None`` values entirely when injecting a
decoded cache snapshot into the per-strategy registry. Because the registry
is a single mutable object reused across every snapshot fed to a strategy
context, a key that legitimately transitions value -> None between two
snapshots (e.g. ``cvd_divergence_5m`` going "BULLISH" -> None, or
``naked_vpoc_nearest_above_{tf}`` clearing once the level is no longer naked)
stayed FROZEN at its last non-None value forever. Any trigger reading that
key downstream (TriggerEvaluator) would see a stale "BULLISH" the fresh
replay never actually produced at that timestamp — a cache-only
false-positive signal.

Fix: ``_feed_snapshot`` now injects None explicitly (``registry.set(key,
None)``) instead of skipping the key, so the per-strategy registry mirrors
the snapshot dict exactly on every pass.
"""
from __future__ import annotations

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    _build_strategy_context,
    _feed_snapshot,
)


def test_none_value_clears_previously_set_registry_key():
    """A value->None transition across two snapshots must clear the key.

    Before the fix this stayed frozen at "BULLISH" (RED). After the fix the
    registry mirrors the snapshot exactly and reads None (GREEN).
    """
    ctx = _build_strategy_context(
        strategy_name="momentum_long",
        date_from="2026-03-10",
        date_to="2026-03-10",
    )

    # S1: cvd_divergence_5m fires BULLISH, with a valid entry price so the
    # snapshot is not short-circuited by the price guard.
    snapshot_1 = {
        "ohlcv_close": 50_000.0,
        "cvd_divergence_5m": "BULLISH",
    }
    _feed_snapshot(ctx, snapshot_1, ts_event_ms=1_710_028_800_000)
    assert ctx.registry.get("cvd_divergence_5m") == "BULLISH"

    # S2: the same key reports None in the next snapshot (the replay's
    # calculator no longer detects a divergence at this timestamp).
    snapshot_2 = {
        "ohlcv_close": 50_010.0,
        "cvd_divergence_5m": None,
    }
    _feed_snapshot(ctx, snapshot_2, ts_event_ms=1_710_028_900_000)

    assert ctx.registry.get("cvd_divergence_5m") is None, (
        "cvd_divergence_5m stayed frozen at a stale non-None value across "
        "snapshots — the per-strategy registry no longer mirrors the "
        "decoded cache snapshot exactly (G1 regression)."
    )


def test_none_injection_does_not_clobber_ohlcv_close_override():
    """The deliberate ohlcv_close live-price override (below the injection
    loop in _feed_snapshot) must still win over a None injected for that
    same key earlier in the same snapshot's values dict — verifies ordering
    is preserved by the G1 fix.
    """
    ctx = _build_strategy_context(
        strategy_name="momentum_long",
        date_from="2026-03-10",
        date_to="2026-03-10",
    )

    snapshot = {
        # ohlcv_close itself is None in this snapshot, but ohlcv_5m_close
        # carries a valid fallback the override block should pick up.
        "ohlcv_close": None,
        "ohlcv_5m_close": 51_000.0,
    }
    _feed_snapshot(ctx, snapshot, ts_event_ms=1_710_028_800_000)

    assert ctx.registry.get("ohlcv_close") == 51_000.0
