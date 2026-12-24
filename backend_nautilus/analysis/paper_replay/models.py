"""Normalized data model for paper-session vs Replay comparison."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Decision:
    """One entry decision/submission on either side.

    `timestamp_ms` is the exchange/decision instant (intended_time). Fill
    fields are None when the order was killed/refused/unfilled.
    """

    timestamp_ms: int
    side: str
    decision_price: float | None = None
    submit_time_ms: int | None = None
    submit_price: float | None = None
    fill_time_ms: int | None = None
    fill_price: float | None = None
    status: str = "filled"  # filled | killed | submitted
    client_order_id: str | None = None
    processing_delay_ms: int | None = None
    best_bid: float | None = None
    best_ask: float | None = None
    quote_ts_ms: int | None = None


@dataclass(frozen=True)
class TradeLeg:
    """One realized ledger leg (full trade or partial exit leg)."""

    entry_intended_time_ms: int
    side: str
    decision_price: float | None
    entry_submit_time_ms: int | None
    entry_submit_price: float | None
    entry_fill_time_ms: int | None
    entry_price: float | None
    exit_time_ms: int | None
    exit_price: float | None
    exit_reason: str | None
    pnl_net: float | None
    entry_fee: float | None = None
    exit_fee: float | None = None
    is_partial: bool = False
    quantity: float | None = None
    client_order_id: str | None = None


@dataclass(frozen=True)
class ConditionSample:
    """Watched-key/condition state at an exchange instant (change point)."""

    timestamp_ms: int
    values: dict[str, Any] = field(default_factory=dict)
    required_met: dict[str, bool] = field(default_factory=dict)
    optional_met: dict[str, bool] = field(default_factory=dict)
    full_condition: bool = False
    discontinuity: bool = False
    position_open: bool | None = None
    processing_time_ms: int | None = None
    cooldown_remaining_ms: int | None = None
    position_side: str | None = None
    position_quantity: float | None = None
    held_keys: tuple[str, ...] = ()
    skipped_snapshots: int | None = None
    pending_deferred: bool | None = None
    limit_entry: bool | None = None


@dataclass(frozen=True)
class EvalPoint:
    timestamp_ms: int
    signal: str
    required_met: dict[str, bool] | None = None
    optional_met: dict[str, bool] | None = None


@dataclass(frozen=True)
class SessionData:
    name: str
    decisions: tuple[Decision, ...] = ()
    trades: tuple[TradeLeg, ...] = ()
    conditions: tuple[ConditionSample, ...] = ()
    evaluations: tuple[EvalPoint, ...] = ()
    start_ms: int | None = None
    end_ms: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


class PaperSession(SessionData):
    """Paper session artifacts (snapshot + optional session trace)."""


class ReplaySession(SessionData):
    """Fresh Replay artifacts (trades/metrics + evaluation trace)."""
