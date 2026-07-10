"""JD-R3 FIX A — position-open vs flat data source for the deferred 4h/1D
context refresh in ``nautilus_cache_evaluator._feed_snapshot``.

Background (see bar_snapshot_actor.py + nautilus_cache_evaluator.py for the
full analysis): at a coincident 4h boundary, a fresh replay dispatches
``on_bar(5m)`` (which runs the exit loop + ``_evaluate()``) STRICTLY BEFORE
``on_bar(4h)`` (which calls ``_update_context`` unconditionally). Two
consequences:

  - If a position is OPEN throughout that ``on_bar(5m)`` dispatch,
    ``_evaluate()`` early-returns on its position gate WITHOUT ever calling
    ``_update_context`` — so the FIRST (and only) call for this boundary is
    ``on_bar(4h)``'s, which reads registry state AFTER every 4h/1D indicator
    actor has already published its POST-boundary values.

  - If the position is FLAT (or becomes flat during the exit loop),
    ``_evaluate()`` DOES run within the SAME ``on_bar(5m)`` dispatch — i.e.
    strictly BEFORE ``on_bar(4h)`` — and its own lazy refresh (if the cached
    context looks stale) is the FIRST call for this boundary, reading
    PRE-boundary registry state.  ``ContextEvaluator.evaluate()`` caches per
    boundary_ms (context_evaluator.py:98-101), so the later ``on_bar(4h)``
    call for the SAME boundary_ms becomes a pure no-op regardless of what the
    registry holds by then.

The Cribado cache lane has no separate on_bar(4h)/on_bar(5m) dispatch — one
``_feed_snapshot`` call per 5m snapshot, with a single explicit deferred
``_update_context`` call standing in for "on_bar(4h) already ran". These
tests assert that call reads the CORRECT source (POST-boundary when a
position is open across the crossing, PRE-boundary when flat) and that the
main registry state is restored to PRE-boundary afterward so the entry path
never observes POST-boundary data — the exact regression the FIX-1 overlay
(commit 2577c525) introduced and this redesign fixes.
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


class TestPositionOpenReadsPostBoundary:
    def test_deferred_refresh_reads_post_htf_values_while_position_open(self):
        """The core FIX A assertion for the position-open case: the deferred
        _update_context call must observe the POST-boundary value, mirroring
        on_bar(4h) firing after every 4h actor has already published fresh
        data."""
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
        strategy._check_exit_at_price = lambda *a, **kw: False  # position stays open
        strategy._current_position = object()  # sentinel: OPEN

        # Seed the first boundary — PRE value present, no crossing yet.
        _feed_snapshot(ctx, _snapshot_values(probe="PRE_0"), ts_event_ms=0)
        assert observed == []

        # Cross into the next 4h period: main `values` still PRE-boundary
        # (mirrors BarSnapshotActor never overlaying `values`), but
        # `values_post_htf` carries the POST-boundary value.
        _feed_snapshot(
            ctx,
            _snapshot_values(probe="PRE_1"),
            ts_event_ms=_PERIOD_4H_MS,
            values_post_htf={_PROBE_KEY: "POST_1"},
        )

        assert observed == ["POST_1"], (
            "the position-open deferred refresh must read the POST-boundary "
            "value, not the PRE-boundary main snapshot value"
        )

    def test_registry_is_restored_to_pre_boundary_after_the_refresh(self):
        """After the deferred refresh fires (position-open case), the
        registry must be restored to the PRE-boundary value for any
        downstream read in this same snapshot (direct 4h conditions,
        _evaluate's own lazy refresh) — mirroring the replay, where
        on_bar(4h) hasn't happened yet from this on_bar(5m) dispatch's point
        of view."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        strategy = ctx.strategy
        registry = ctx.registry

        strategy._update_context = lambda now_ms: None
        strategy._evaluate = lambda now_ms: None
        strategy._check_exit_at_price = lambda *a, **kw: False
        strategy._current_position = object()

        _feed_snapshot(ctx, _snapshot_values(probe="PRE_0"), ts_event_ms=0)
        _feed_snapshot(
            ctx,
            _snapshot_values(probe="PRE_1"),
            ts_event_ms=_PERIOD_4H_MS,
            values_post_htf={_PROBE_KEY: "POST_1"},
        )

        assert registry.get(_PROBE_KEY) == "PRE_1", (
            "the registry must be restored to the PRE-boundary main-snapshot "
            "value after the deferred refresh, not left holding POST-boundary "
            "data for the rest of this snapshot's processing"
        )


class TestFlatCaseReadsPreBoundaryOnly:
    def test_deferred_refresh_reads_pre_htf_values_when_flat(self):
        """FIX A regression guard: when flat, the deferred refresh must NEVER
        see the POST-boundary overlay — injecting it (the reverted FIX 1
        behavior) would classify MarketMode from data a flat-case fresh
        replay never has at this instant (both judges caught this)."""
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
        strategy._current_position = None  # sentinel: FLAT

        _feed_snapshot(ctx, _snapshot_values(probe="PRE_0"), ts_event_ms=0)
        assert observed == []

        _feed_snapshot(
            ctx,
            _snapshot_values(probe="PRE_1"),
            ts_event_ms=_PERIOD_4H_MS,
            values_post_htf={_PROBE_KEY: "POST_1"},
        )

        assert observed == ["PRE_1"], (
            "the flat-case deferred refresh must read the PRE-boundary "
            "main-snapshot value, never the POST-boundary overlay"
        )

    def test_position_closed_by_the_exit_loop_still_reads_pre_boundary(self):
        """If the exit loop closes the position on THIS boundary snapshot
        (position open at entry to _feed_snapshot, flat by the time the
        deferred refresh block runs), the refresh must still read
        PRE-boundary data — mirroring the replay, where _evaluate() (now
        unblocked) runs within the SAME on_bar(5m) dispatch, strictly BEFORE
        on_bar(4h)."""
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
        strategy._current_position = object()  # OPEN at entry to the snapshot

        def _close_on_exit(*_a, **_kw):
            strategy._current_position = None  # exit loop closes it
            return True

        strategy._check_exit_at_price = _close_on_exit

        _feed_snapshot(ctx, _snapshot_values(probe="PRE_0"), ts_event_ms=0)
        assert observed == []

        _feed_snapshot(
            ctx,
            _snapshot_values(probe="PRE_1"),
            ts_event_ms=_PERIOD_4H_MS,
            values_post_htf={_PROBE_KEY: "POST_1"},
        )

        assert observed == ["PRE_1"]


class TestValuesPostHtfDefaultsGracefullyOnOldCache:
    def test_no_values_post_htf_argument_behaves_like_before_this_fix(self):
        """A cache artifact built before this fix carries no `values_post_htf`
        — the default `None` argument must not crash, and the deferred
        refresh must simply read whatever is in the registry already (no
        injection, no restore) — a graceful, non-fatal degrade."""
        ctx = _build_strategy_context(
            strategy_name="momentum_long",
            date_from="2026-03-10",
            date_to="2026-03-10",
        )
        strategy = ctx.strategy
        calls: list[float] = []
        strategy._update_context = lambda now_ms: calls.append(now_ms)
        strategy._evaluate = lambda now_ms: None
        strategy._check_exit_at_price = lambda *a, **kw: False
        strategy._current_position = object()

        _feed_snapshot(ctx, _snapshot_values(), ts_event_ms=0)
        _feed_snapshot(ctx, _snapshot_values(), ts_event_ms=_PERIOD_4H_MS)

        assert calls == [float(_PERIOD_4H_MS)]
