"""AggTrade warmup helper for ImbalanceCalculator.

Klines cannot seed imbalance faithfully because imbalance needs price-level and
aggressor-side distribution. This helper replays prior aggTrades through the
same calculator methods used by normal replay.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator, TIMEFRAMES


@dataclass(frozen=True)
class ImbalanceWarmupResult:
    calculator: ImbalanceCalculator
    processed_trades: int
    closed_periods: dict[str, int]
    status: str


def warm_imbalance_from_aggtrades(
    trades: Iterable[dict],
    *,
    replay_start_ms: int,
    timeframes: Sequence[str] = tuple(TIMEFRAMES.keys()),
) -> ImbalanceWarmupResult:
    """Warm an ImbalanceCalculator using only trades before replay start.

    Args:
        trades: normalized aggTrades with timestamp, price, quantity,
            is_buyer_maker.
        replay_start_ms: first timestamp of the actual replay window. Trades at
            or after this timestamp are excluded to prevent future leakage.
        timeframes: timeframe histories to close during warmup.
    """
    selected_tfs = tuple(timeframes)
    for tf in selected_tfs:
        if tf not in TIMEFRAMES:
            raise ValueError(f"Unsupported timeframe: {tf}")

    calc = ImbalanceCalculator()
    prior_trades = sorted(
        (trade for trade in trades if int(trade["timestamp"]) < replay_start_ms),
        key=lambda trade: int(trade["timestamp"]),
    )
    closed_periods = {tf: 0 for tf in selected_tfs}
    current_periods: dict[str, int | None] = {tf: None for tf in selected_tfs}

    for trade in prior_trades:
        ts_ms = int(trade["timestamp"])
        _close_elapsed_periods(calc, selected_tfs, current_periods, closed_periods, ts_ms)
        calc.add_trade(_normalize_trade(trade))

    if prior_trades:
        for tf in selected_tfs:
            if current_periods[tf] is not None:
                calc.close_period(tf)
                closed_periods[tf] += 1

    return ImbalanceWarmupResult(
        calculator=calc,
        processed_trades=len(prior_trades),
        closed_periods=closed_periods,
        status="warmed" if prior_trades else "cold_no_trades",
    )


def _close_elapsed_periods(
    calc: ImbalanceCalculator,
    timeframes: Sequence[str],
    current_periods: dict[str, int | None],
    closed_periods: dict[str, int],
    ts_ms: int,
) -> None:
    for tf in timeframes:
        duration_ms = TIMEFRAMES[tf] * 1000
        period_start = (ts_ms // duration_ms) * duration_ms
        current = current_periods[tf]
        if current is None:
            current_periods[tf] = period_start
            continue
        while period_start > current:
            calc.close_period(tf)
            closed_periods[tf] += 1
            current += duration_ms
        current_periods[tf] = current


def _normalize_trade(trade: dict) -> dict:
    return {
        "price": float(trade["price"]),
        "quantity": float(trade["quantity"]),
        "is_buyer_maker": bool(trade["is_buyer_maker"]),
    }
