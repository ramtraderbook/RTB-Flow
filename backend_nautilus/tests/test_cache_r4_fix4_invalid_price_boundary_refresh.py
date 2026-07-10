"""JD-R4 FIX 4 — the deferred 4h/1D context refresh must fire at the boundary
snapshot itself even when that snapshot's price is invalid.

Root cause: the G10 price guard used to be a hard `return` positioned BEFORE
the deferred context-refresh block in `_feed_snapshot`. At a 4h boundary
where the snapshot's price happened to be invalid (near-unreachable since the
ohlcv_close bar-event fix — `ohlcv_close` is ~always valid post-fix — but
real, reproducible with a synthetic snapshot), the position-open POST-htf
refresh was deferred to the NEXT valid-price snapshot — one snapshot LATE vs
the fresh replay, where `on_bar(4h)` is an INDEPENDENT actor dispatch that
refreshes context regardless of what the coincident 5m bar's price looks
like (the price guard only gates on_bar(5m)'s own exit/evaluate logic, never
on_bar(4h)).

This test proves the fix directly against `_feed_snapshot`, mirroring the
spy pattern of test_cache_r3_fixA_htf_context_source.py: a position is open,
the boundary snapshot's price is invalid, and the POST-boundary value must
still be observed by the deferred refresh on THAT SAME snapshot — not
deferred.
"""
from __future__ import annotations

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    _build_strategy_context,
    _feed_snapshot,
)

_PERIOD_4H_MS = 4 * 3600 * 1_000  # 14_400_000

_PROBE_KEY = "cvd_divergence_4h_strength"


def _snapshot_values(price: float = 50_000.0, probe: str | None = None) -> dict:
    values = {"ohlcv_close": price}
    if probe is not None:
        values[_PROBE_KEY] = probe
    return values


class TestInvalidPriceBoundaryStillRefreshesImmediately:
    def test_position_open_invalid_price_boundary_refresh_fires_now_reads_post(self):
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        strategy = ctx.strategy
        registry = ctx.registry

        observed: list[object] = []

        def _spy_update_context(now_ms):
            observed.append(registry.get(_PROBE_KEY))

        strategy._update_context = _spy_update_context
        strategy._evaluate = lambda now_ms: None
        strategy._check_exit_at_price = lambda *a, **kw: False
        strategy._current_position = object()  # sentinel: OPEN

        # Seed the first boundary.
        _feed_snapshot(ctx, _snapshot_values(probe="PRE_0"), ts_event_ms=0)
        assert observed == []
        assert ctx.last_4h_boundary_ms == 0

        # Cross into the next 4h period with an INVALID price (price=0.0).
        # Before FIX 4, this would early-return before the refresh block —
        # the refresh would defer to the next valid-price snapshot.
        _feed_snapshot(
            ctx,
            {"ohlcv_close": 0.0, _PROBE_KEY: "PRE_1"},
            ts_event_ms=_PERIOD_4H_MS,
            values_post_htf={_PROBE_KEY: "POST_1"},
        )

        assert observed == ["POST_1"], (
            "JD-R4 FIX 4: the position-open deferred refresh must fire on "
            "THIS SAME invalid-price boundary snapshot and read the "
            "POST-boundary value, not be deferred to the next valid-price "
            "snapshot"
        )
        assert ctx.context_refresh_pending is False, (
            "the crossing must be fully consumed (refresh applied) even "
            "though the price was invalid on this snapshot"
        )
        assert ctx.last_4h_boundary_ms == _PERIOD_4H_MS

    def test_exit_loop_and_evaluate_still_skipped_on_invalid_price(self):
        """FIX 4 must not regress G10: the price-dependent exit loop and the
        entry-path _evaluate() call must still be skipped when the price is
        invalid — only the (price-independent) boundary refresh runs early."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        strategy = ctx.strategy

        exit_calls: list[float] = []
        evaluate_calls: list[float] = []
        strategy._update_context = lambda now_ms: None
        strategy._evaluate = lambda now_ms: evaluate_calls.append(now_ms)
        strategy._check_exit_at_price = lambda price, *a, **kw: exit_calls.append(price) or False
        strategy._current_position = object()

        _feed_snapshot(ctx, _snapshot_values(probe="PRE_0"), ts_event_ms=0)
        exit_calls.clear()
        evaluate_calls.clear()
        _feed_snapshot(
            ctx,
            {"ohlcv_close": 0.0, _PROBE_KEY: "PRE_1"},
            ts_event_ms=_PERIOD_4H_MS,
            values_post_htf={_PROBE_KEY: "POST_1"},
        )

        assert exit_calls == [], "exit loop must not run on an invalid-price snapshot"
        assert evaluate_calls == [], "_evaluate must not run on an invalid-price snapshot"

    def test_flat_case_invalid_price_boundary_reads_post(self):
        """Flat-case, INVALID-price boundary: unlike the valid-price flat
        case (which reads PRE because `_evaluate()`'s own lazy refresh runs
        first within the SAME on_bar(5m) dispatch, strictly before
        on_bar(4h)), an invalid-price boundary makes on_bar(4h) the FIRST
        `ContextEvaluator` caller for this boundary in the fresh replay —
        `_evaluate()` never runs on an invalid-price bar at all (G10
        early-return). on_bar(4h) always reads POST-boundary state (every
        4h/1D actor has already published by the time it fires), so to
        match the replay, the cache lane's deferred refresh must ALSO read
        POST here, regardless of position.

        A prior version of this test asserted the opposite (PRE) — that
        PINNED the divergent behavior instead of catching it. This is the
        corrected assertion (JD-A-004)."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        strategy = ctx.strategy
        registry = ctx.registry

        observed: list[object] = []

        def _spy_update_context(now_ms):
            observed.append(registry.get(_PROBE_KEY))

        strategy._update_context = _spy_update_context
        strategy._evaluate = lambda now_ms: None
        strategy._current_position = None  # FLAT

        _feed_snapshot(ctx, _snapshot_values(probe="PRE_0"), ts_event_ms=0)
        _feed_snapshot(
            ctx,
            {"ohlcv_close": 0.0, _PROBE_KEY: "PRE_1"},
            ts_event_ms=_PERIOD_4H_MS,
            values_post_htf={_PROBE_KEY: "POST_1"},
        )

        assert observed == ["POST_1"]

    def test_flat_case_valid_price_boundary_still_reads_pre(self):
        """Valid-price flat case is UNCHANGED by FIX 4: `_evaluate()` runs
        within this same on_bar(5m) dispatch, strictly before on_bar(4h), so
        its own lazy refresh locks in PRE-boundary state first — exactly
        like before this fix."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        strategy = ctx.strategy
        registry = ctx.registry

        observed: list[object] = []

        def _spy_update_context(now_ms):
            observed.append(registry.get(_PROBE_KEY))

        strategy._update_context = _spy_update_context
        strategy._evaluate = lambda now_ms: None
        strategy._current_position = None  # FLAT

        _feed_snapshot(ctx, _snapshot_values(probe="PRE_0"), ts_event_ms=0)
        _feed_snapshot(
            ctx,
            {"ohlcv_close": 50_000.0, _PROBE_KEY: "PRE_1"},
            ts_event_ms=_PERIOD_4H_MS,
            values_post_htf={_PROBE_KEY: "POST_1"},
        )

        assert observed == ["PRE_1"]
