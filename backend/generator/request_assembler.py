"""Server-owned admission mapping for the screening milestone."""

from __future__ import annotations

from typing import Any

from backend.generator.strategy_intent import (
    Direction,
    IndicatorModule,
    StrategyRequest,
    Timeframe,
)


def _value(source: Any, name: str, default: Any = None) -> Any:
    if isinstance(source, dict):
        return source.get(name, default)
    return getattr(source, name, default)


def assemble_strategy_request(
    *, run_id: str, strategy_brief: str, run_config: Any
) -> StrategyRequest:
    """Build the complete request from server-validated Generator controls.

    Natural language remains untrusted prose. It never determines execution or
    economics; those values come from the validated run configuration.
    """

    if not run_id:
        raise ValueError("run_id is required")
    normalized_brief = strategy_brief.strip()
    if not normalized_brief:
        raise ValueError("strategy_brief must contain non-whitespace text")

    max_iterations = int(_value(run_config, "max_iterations", 0))
    if max_iterations < 2:
        raise ValueError("screening milestone requires max_iterations >= 2")

    filters = _value(run_config, "indicator_filters", {}) or {}
    modules = filters.get("modules") if isinstance(filters, dict) else None
    if not modules:
        modules = ("general", "orderflow", "technical", "depth")

    return StrategyRequest(
        original_instruction=strategy_brief,
        strategy_brief=normalized_brief,
        assumptions=(),
        ambiguities=(),
        direction=Direction(_value(run_config, "direction")),
        allowed_modules=tuple(IndicatorModule(item) for item in modules),
        trigger_timeframes=tuple(
            Timeframe(item) for item in _value(run_config, "trigger_timeframes", ())
        ),
        context_timeframes=tuple(
            Timeframe(item) for item in _value(run_config, "context_timeframes", ())
        ),
        date_window={
            "date_from": _value(run_config, "date_from"),
            "date_to": _value(run_config, "date_to"),
        },
        economics={
            "initial_capital": _value(run_config, "initial_capital"),
            "leverage": _value(run_config, "leverage"),
            "slippage_pct": _value(run_config, "slippage_pct"),
            "taker_fee": _value(run_config, "taker_fee"),
            "maker_fee": _value(run_config, "maker_fee"),
        },
        execution_constraints={
            "backtest_mode": _value(run_config, "backtest_mode"),
            "max_iterations": max_iterations,
            "use_nautilus": True,
        },
        mode="automatic",
        idempotency_key=f"milestone:{run_id}",
    )
