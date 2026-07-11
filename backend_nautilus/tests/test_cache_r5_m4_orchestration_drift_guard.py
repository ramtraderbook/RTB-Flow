"""JD-A-R5 FIX M4 (structural drift) — golden ordering guard for
``nautilus_cache_evaluator._feed_snapshot``.

``_feed_snapshot`` re-implements the ORCHESTRATION of
``YAMLSignalStrategy.on_bar`` (daily reset, exit loop, 4h context refresh,
then ``_evaluate``) instead of calling ``on_bar`` directly. The CONDITION
LOGIC is single-sourced (``strategy._evaluate``), but the wrapper's
orchestration is hand-duplicated — the root cause of the whole R2-R4 bug
saga (the 4h/midnight/invalid-price bugs documented at length inline in
``_feed_snapshot`` all came from this wrapper drifting from ``on_bar``'s
real dispatch order).

A full refactor to route the cache lane through the real ``on_bar``/
``on_trade_tick`` dispatch is OUT OF SCOPE (high risk — the cache format has
no raw tick stream, only 5m snapshots; see the module's own residual-risk
notes). Per the fix brief's fallback, this test instead pins the KEY
ORDERING INVARIANTS ``_feed_snapshot`` MUST preserve, so a future edit that
silently reorders them fails LOUDLY instead of drifting into another
multi-round bug hunt:

  1. daily reset fires FIRST, unconditionally, before anything price/context
     dependent (JD-A "daily reset timing" fix).
  2. the price-dependent exit loop (when a position is open and price is
     valid) fires BEFORE the deferred 4h context refresh (JD-A-001 —
     exit-loop-before-context-refresh).
  3. the deferred context refresh (when pending) fires BEFORE ``_evaluate``.
  4. flat=PRE / open=POST: the context refresh reads the POST-boundary
     overlay ONLY when a position is open at refresh time; on a flat/just-
     closed snapshot it reads the ordinary PRE-boundary registry state.

This is a REGRESSION guard (documents present, verified-correct ordering),
not a claim that the current ordering is exhaustively proven correct from
first principles — that verification already happened across the R2-R4 JD
rounds referenced throughout ``_feed_snapshot``'s own inline comments.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_STRATEGIES_DIR = str(_REPO_ROOT / "backend" / "signals" / "strategies")
_STRATEGY_NAME = "05152026_diagnostic_vwap_tap_fidelity"

_FOUR_H_MS = 4 * 3600 * 1000


def _requires_strategy() -> bool:
    return (Path(_STRATEGIES_DIR) / f"{_STRATEGY_NAME}.yaml").exists()


pytestmark = pytest.mark.skipif(
    not _requires_strategy(), reason=f"canary strategy {_STRATEGY_NAME}.yaml not found"
)


def _build_ctx():
    from backend_nautilus.backtest.nautilus_cache_evaluator import _build_strategy_context

    ctx = _build_strategy_context(
        _STRATEGY_NAME,
        strategies_dir=_STRATEGIES_DIR,
        date_from="2026-03-10",
        date_to="2026-03-10",
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        execution_mode="compat_fixed_slippage",
    )
    assert not ctx.invalid_strategy
    return ctx


class TestOrderingInvariantsWithAnOpenPosition:
    def test_daily_reset_then_exit_loop_then_context_refresh_then_evaluate(self, monkeypatch):
        from backend_nautilus.backtest.nautilus_cache_evaluator import _feed_snapshot

        ctx = _build_ctx()
        strategy = ctx.strategy

        order: list[str] = []

        orig_daily_reset = strategy._maybe_daily_reset
        orig_check_exit = strategy._check_exit_at_price
        orig_update_context = strategy._update_context
        orig_evaluate = strategy._evaluate

        def _spy_daily_reset(ts):
            order.append("daily_reset")
            return orig_daily_reset(ts)

        def _spy_check_exit(price, ts, **kwargs):
            order.append("exit_check")
            return False  # never actually exit — keep the position open

        def _spy_update_context(ts):
            order.append("context_refresh")
            return orig_update_context(ts)

        def _spy_evaluate(ts):
            order.append("evaluate")
            return orig_evaluate(ts)

        monkeypatch.setattr(strategy, "_maybe_daily_reset", _spy_daily_reset)
        monkeypatch.setattr(strategy, "_check_exit_at_price", _spy_check_exit)
        monkeypatch.setattr(strategy, "_update_context", _spy_update_context)
        monkeypatch.setattr(strategy, "_evaluate", _spy_evaluate)

        # Seed the FIRST snapshot (pre-boundary) — establishes
        # ctx.last_4h_boundary_ms without yet crossing a boundary.
        _feed_snapshot(ctx, {"ohlcv_close": 100.0}, ts_event_ms=0)
        order.clear()

        # Fake an OPEN position so the exit loop actually runs.
        strategy._current_position = SimpleNamespace(direction="LONG")

        # Feed a snapshot AT the 4h boundary — this must trigger the deferred
        # context refresh after the exit loop.
        _feed_snapshot(ctx, {"ohlcv_close": 101.0}, ts_event_ms=_FOUR_H_MS)

        assert order == [
            "daily_reset",
            "exit_check", "exit_check", "exit_check",  # seg_low, seg_high, seg_close
            "context_refresh",
            "evaluate",
        ], f"orchestration order drifted from the documented invariant: {order}"


class TestOrderingInvariantsWhenFlat:
    def test_daily_reset_then_context_refresh_then_evaluate_no_exit_loop(self, monkeypatch):
        """When flat, the exit loop must NOT run at all (nothing to exit),
        but daily_reset -> context_refresh -> evaluate must still hold."""
        from backend_nautilus.backtest.nautilus_cache_evaluator import _feed_snapshot

        ctx = _build_ctx()
        strategy = ctx.strategy
        assert strategy._current_position is None  # flat by construction

        order: list[str] = []

        orig_daily_reset = strategy._maybe_daily_reset
        orig_check_exit = strategy._check_exit_at_price
        orig_update_context = strategy._update_context
        orig_evaluate = strategy._evaluate

        def _spy_daily_reset(ts):
            order.append("daily_reset")
            return orig_daily_reset(ts)

        def _spy_check_exit(price, ts, **kwargs):
            order.append("exit_check")
            return False

        def _spy_update_context(ts):
            order.append("context_refresh")
            return orig_update_context(ts)

        def _spy_evaluate(ts):
            order.append("evaluate")
            return orig_evaluate(ts)

        monkeypatch.setattr(strategy, "_maybe_daily_reset", _spy_daily_reset)
        monkeypatch.setattr(strategy, "_check_exit_at_price", _spy_check_exit)
        monkeypatch.setattr(strategy, "_update_context", _spy_update_context)
        monkeypatch.setattr(strategy, "_evaluate", _spy_evaluate)

        _feed_snapshot(ctx, {"ohlcv_close": 100.0}, ts_event_ms=0)
        order.clear()

        _feed_snapshot(ctx, {"ohlcv_close": 101.0}, ts_event_ms=_FOUR_H_MS)

        assert "exit_check" not in order, (
            f"exit loop ran while flat (no open position) — {order}"
        )
        assert order == ["daily_reset", "context_refresh", "evaluate"], (
            f"orchestration order drifted from the documented invariant: {order}"
        )


class TestFlatPreOpenPostContextSource:
    def test_open_position_context_refresh_reads_post_htf_overlay(self, monkeypatch):
        """flat=PRE / open=POST: with a position OPEN, the deferred context
        refresh must read the POST-boundary overlay values, not the ordinary
        PRE-boundary registry state, for the SAME htf key."""
        from backend_nautilus.backtest.nautilus_cache_evaluator import _feed_snapshot

        ctx = _build_ctx()
        strategy = ctx.strategy

        seen_during_refresh: dict = {}
        orig_update_context = strategy._update_context

        def _spy_update_context(ts):
            seen_during_refresh["cvd_divergence_bullish_confluence"] = (
                ctx.registry.get("cvd_divergence_bullish_confluence")
            )
            return orig_update_context(ts)

        monkeypatch.setattr(strategy, "_update_context", _spy_update_context)
        monkeypatch.setattr(strategy, "_check_exit_at_price", lambda *a, **kw: False)

        _feed_snapshot(
            ctx,
            {"ohlcv_close": 100.0, "cvd_divergence_bullish_confluence": "PRE_VALUE"},
            ts_event_ms=0,
        )

        strategy._current_position = SimpleNamespace(direction="LONG")

        _feed_snapshot(
            ctx,
            {"ohlcv_close": 101.0, "cvd_divergence_bullish_confluence": "PRE_VALUE"},
            ts_event_ms=_FOUR_H_MS,
            values_post_htf={"cvd_divergence_bullish_confluence": "POST_VALUE"},
        )

        assert seen_during_refresh.get("cvd_divergence_bullish_confluence") == "POST_VALUE", (
            "context refresh with an OPEN position must read the POST-boundary "
            f"overlay value, saw: {seen_during_refresh}"
        )
        # And the main registry state is restored to PRE afterward for any
        # subsequent read in this same snapshot.
        assert ctx.registry.get("cvd_divergence_bullish_confluence") == "PRE_VALUE"

    def test_flat_position_context_refresh_reads_pre_boundary_state(self, monkeypatch):
        """flat=PRE: with NO open position, the deferred context refresh
        must read ordinary PRE-boundary state, never the POST overlay."""
        from backend_nautilus.backtest.nautilus_cache_evaluator import _feed_snapshot

        ctx = _build_ctx()
        strategy = ctx.strategy
        assert strategy._current_position is None

        seen_during_refresh: dict = {}
        orig_update_context = strategy._update_context

        def _spy_update_context(ts):
            seen_during_refresh["cvd_divergence_bullish_confluence"] = (
                ctx.registry.get("cvd_divergence_bullish_confluence")
            )
            return orig_update_context(ts)

        monkeypatch.setattr(strategy, "_update_context", _spy_update_context)

        _feed_snapshot(
            ctx,
            {"ohlcv_close": 100.0, "cvd_divergence_bullish_confluence": "PRE_VALUE"},
            ts_event_ms=0,
        )
        _feed_snapshot(
            ctx,
            {"ohlcv_close": 101.0, "cvd_divergence_bullish_confluence": "PRE_VALUE"},
            ts_event_ms=_FOUR_H_MS,
            values_post_htf={"cvd_divergence_bullish_confluence": "POST_VALUE"},
        )

        assert seen_during_refresh.get("cvd_divergence_bullish_confluence") == "PRE_VALUE", (
            "context refresh while FLAT must read PRE-boundary state, never "
            f"the POST overlay, saw: {seen_during_refresh}"
        )
