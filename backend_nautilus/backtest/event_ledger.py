"""Native Nautilus event ledger for backtest execution metrics."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any


@dataclass
class NativeEventLedger:
    """Small append-only ledger for Nautilus-native execution events."""

    native_trade_history: list[dict[str, Any]] = field(default_factory=list)
    order_events: list[dict[str, Any]] = field(default_factory=list)
    position_events: list[dict[str, Any]] = field(default_factory=list)
    commission_events: list[dict[str, Any]] = field(default_factory=list)
    all_equity: list[dict[str, Any]] = field(default_factory=list)
    sanity_counters: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    @property
    def equity_snapshots(self) -> list[dict[str, Any]]:
        """Alias used by reports/tests while preserving existing naming."""
        return self.all_equity

    def record_trade(self, trade: dict[str, Any]) -> None:
        self.native_trade_history.append(trade)
        self.sanity_counters["trades"] += 1

    def record_commission(self, commission_event: dict[str, Any]) -> None:
        self.commission_events.append(commission_event)
        self.sanity_counters["commission_events"] += 1

    def record_order_event(self, order_event: dict[str, Any]) -> None:
        self.order_events.append(order_event)
        self.sanity_counters["order_events"] += 1

    def record_position_event(self, position_event: dict[str, Any]) -> None:
        self.position_events.append(position_event)
        self.sanity_counters["position_events"] += 1

    def record_equity(self, equity_snapshot: dict[str, Any]) -> None:
        self.all_equity.append(equity_snapshot)
        self.sanity_counters["equity_snapshots"] += 1
