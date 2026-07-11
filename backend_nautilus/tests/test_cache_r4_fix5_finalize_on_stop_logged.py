"""JD-R4 FIX 5 — ``_finalize_strategy``'s ``on_stop()`` exception must be
LOGGED, not silently swallowed.

Root cause: ``try: ctx.strategy.on_stop() except Exception: pass`` — an
exception during ``on_stop()`` (which drives ``ExitManager.force_close_all``)
could mean an end-of-window OPEN position silently fails to close and
vanishes from ``trade_history`` with zero trace. Control flow must stay
unchanged (a broken on_stop() for one strategy must not abort the whole
finalize/metrics path in a batch run) — only observability changes.
"""
from __future__ import annotations

import logging

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    _build_strategy_context,
    _finalize_strategy,
)


class _FakeCacheContext:
    code_hash = "test-hash"
    actor_plan_hash = "test-plan-hash"
    execution_mode = "compat_fixed_slippage"


def test_on_stop_exception_is_logged_not_silently_swallowed(caplog):
    # JD-B-001 fix: momentum_long has `module: "depth"` exit_conditions, and
    # the L2 guard now runs UNSCOPED (no depth skip) in the cache lane —
    # matching the fresh replay's on_start check — so momentum_long is
    # correctly flagged invalid_strategy=True at context-build time here
    # (depth is inactive in this bridge), which short-circuits before
    # on_stop() is ever reached. Use a strategy with NO depth exit_condition
    # so this test can still exercise the finalize-on-stop LOGGING path.
    ctx = _build_strategy_context(
        strategy_name="cvd_divergence_reversal_long",
        date_from="2026-03-10",
        date_to="2026-03-10",
    )
    assert not ctx.invalid_strategy, (
        "fixture strategy must build valid (no depth exit_condition) to "
        "reach the on_stop() finalize path this test targets"
    )

    def _boom():
        raise RuntimeError("force_close_all blew up")

    ctx.strategy.on_stop = _boom

    with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.nautilus_cache_evaluator"):
        # Must NOT raise — control flow unchanged.
        trades, metrics, strategy = _finalize_strategy(
            ctx,
            initial_capital=500.0,
            cache_path=__import__("pathlib").Path("."),
            requested_dates=["2026-03-10"],
            validated_dates=["2026-03-10"],
            cache_context=_FakeCacheContext(),
        )

    assert trades == []
    assert metrics["result_class"] == "SCREENING"
    assert any(
        "on_stop() raised" in record.message for record in caplog.records
    ), "the on_stop() exception must be logged, not silently swallowed"

    # JD-A-007: the log line must identify WHICH strategy raised — the old
    # `getattr(ctx.strategy, "_strategy_name", "<unknown>")` always printed
    # the literal "<unknown>" (that attribute is never assigned). The YAML
    # strategy loaded here is named "cvd_divergence_reversal_long" internally
    # (its own `name:` field) — assert the real identifier appears, and that
    # the useless "<unknown>" placeholder does not.
    on_stop_records = [r for r in caplog.records if "on_stop() raised" in r.message]
    assert on_stop_records, "expected at least one on_stop() log record"
    assert all("<unknown>" not in r.message for r in on_stop_records), (
        "on_stop() log must not fall back to the useless '<unknown>' placeholder"
    )
    assert any("cvd_divergence_reversal_long" in r.message for r in on_stop_records)
