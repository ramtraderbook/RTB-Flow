"""Research funding boundary helpers.

A position held from entry to the next execution pays funding settlements with
entry_time < settlement_time < exit_time (same open-interval convention as the
frozen research evaluator). Long pays a positive rate.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FundingEvent:
    timestamp_ms: int
    rate: float


def load_funding_events(path: str | Path) -> list[FundingEvent]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = payload["rows"] if isinstance(payload, dict) else payload
    events = [FundingEvent(timestamp_ms=int(ts), rate=float(rate)) for ts, rate in rows]
    events.sort(key=lambda e: e.timestamp_ms)
    return events


def funding_events_between(
    events: list[FundingEvent], entry_ms: int, exit_ms: int
) -> list[FundingEvent]:
    return [e for e in events if entry_ms < e.timestamp_ms < exit_ms]


def funding_bps_for_segment(
    events: list[FundingEvent], entry_ms: int, exit_ms: int
) -> float:
    return sum(e.rate * 1e4 for e in funding_events_between(events, entry_ms, exit_ms))


def funding_cost_usdt(
    notional: float,
    target: float,
    events: list[FundingEvent],
    entry_ms: int,
    exit_ms: int,
) -> float:
    """Funding cash cost in USDT (positive = paid by a long, negative = received)."""
    return float(target) * float(notional) * funding_bps_for_segment(
        events, entry_ms, exit_ms
    ) / 1e4
