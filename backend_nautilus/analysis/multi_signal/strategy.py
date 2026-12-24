"""Research-only Nautilus Strategy that executes a verified frozen schedule.

It never generates signals, never places stops, refuses live mode, and uses only
exchange simulation time (tick ts_event). Not registered in any launcher,
YAML directory, Lab route, Generator or bot.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.trading.config import StrategyConfig
from nautilus_trader.trading.strategy import Strategy

from .schedule import (
    ScheduleRow,
    load_verified_schedule,
)

DEFAULT_NOTIONAL_USDT = 100_000.0
DEFAULT_MIN_NOTIONAL_USDT = 100.0
SIZE_EPS = 1e-9


class LiveModeRefusedError(RuntimeError):
    """Raised when the research-only replay strategy is asked to run live."""


def ensure_replay_clock(clock) -> None:
    name = type(clock).__name__
    if name not in {"TestClock", "BacktestClock"}:
        raise LiveModeRefusedError(
            f"multi_signal replay strategy refuses non-backtest clock {name!r}"
        )


def _floor_to_increment(value: float, increment: float) -> float:
    if value <= 0.0 or increment <= 0.0:
        return 0.0
    steps = math.floor(value / increment + SIZE_EPS)
    return round(steps * increment, 9)


def desired_signed_quantity(
    target: float, notional: float, price: float, size_increment: float
) -> float:
    if price <= 0.0:
        raise ValueError("price must be positive")
    raw = float(target) * float(notional) / float(price)
    magnitude = _floor_to_increment(abs(raw), float(size_increment))
    if magnitude <= 0.0:
        return 0.0
    return magnitude if raw > 0.0 else -magnitude


def plan_rebalance(
    current_qty: float,
    target: float,
    notional: float,
    price: float,
    size_increment: float,
    min_notional: float,
) -> tuple[float, str | None]:
    desired = desired_signed_quantity(target, notional, price, size_increment)
    steps = round((desired - float(current_qty)) / float(size_increment))
    delta = round(steps * float(size_increment), 9)
    if abs(delta) <= SIZE_EPS:
        return 0.0, "zero_delta"
    if min_notional > 0.0 and abs(delta) * float(price) < float(min_notional):
        return 0.0, "min_notional"
    return delta, None


class MultiSignalScheduleStrategy(Strategy):
    """Moves fixed notional according to the frozen v4avg target-change schedule."""

    def __init__(
        self,
        *,
        schedule: Sequence[ScheduleRow],
        instrument_id: InstrumentId,
        replay_start_ms: int,
        notional: float = DEFAULT_NOTIONAL_USDT,
        min_notional: float = DEFAULT_MIN_NOTIONAL_USDT,
        flatten_at_ms: int | None = None,
        live_mode: bool = False,
        strategy_id: str = "MULTI-SIGNAL-001",
    ) -> None:
        if live_mode:
            raise LiveModeRefusedError(
                "multi_signal replay strategy is research-only and refuses live mode"
            )
        super().__init__(StrategyConfig(strategy_id=strategy_id))
        rows = sorted(schedule, key=lambda r: (r.execution_time_ms, r.decision_time_ms))
        self._rows = rows
        self._instrument_id = instrument_id
        self._replay_start_ms = int(replay_start_ms)
        self._flatten_at_ms = None if flatten_at_ms is None else int(flatten_at_ms)
        self._notional = float(notional)
        self._min_notional = float(min_notional)
        self._instrument = None
        self._started = False
        self._flattened = False
        self._net_qty = 0.0

        initial_target = 0.0
        first_due = len(rows)
        for idx, row in enumerate(rows):
            if row.execution_time_ms <= self._replay_start_ms:
                initial_target = float(row.target)
            else:
                first_due = idx
                break
        self._initial_target = initial_target
        self._next_due = first_due

        self.orders: list[dict] = []
        self.skips: list[dict] = []
        self.fills: list[dict] = []

    @classmethod
    def from_manifest(
        cls,
        manifest_path: str | Path,
        *,
        instrument_id: InstrumentId,
        replay_start_ms: int,
        **kwargs,
    ) -> "MultiSignalScheduleStrategy":
        schedule = load_verified_schedule(manifest_path)
        return cls(
            schedule=schedule,
            instrument_id=instrument_id,
            replay_start_ms=replay_start_ms,
            **kwargs,
        )

    def on_start(self) -> None:
        ensure_replay_clock(self.clock)
        self._instrument = self.cache.instrument(self._instrument_id)
        if self._instrument is None:
            raise RuntimeError(f"instrument not found in cache: {self._instrument_id}")
        self.subscribe_trade_ticks(self._instrument_id)

    def _rebalance(self, target: float, execution_time_ms: int, tick: TradeTick,
                   *, record_zero_skip: bool) -> None:
        ts_ms = int(tick.ts_event) // 1_000_000
        price = float(tick.price)
        size_increment = float(self._instrument.size_increment)
        delta, reason = plan_rebalance(
            self._net_qty,
            target,
            self._notional,
            price,
            size_increment,
            self._min_notional,
        )
        if reason is not None:
            if record_zero_skip or reason == "min_notional":
                desired = desired_signed_quantity(
                    target, self._notional, price, size_increment
                )
                self.skips.append(
                    {
                        "timestamp_ms": ts_ms,
                        "execution_time_ms": int(execution_time_ms),
                        "target": float(target),
                        "current_qty": float(self._net_qty),
                        "desired_qty": float(desired),
                        "reason": reason,
                        "delta_notional": float(abs(delta) * price),
                    }
                )
            return
        qty = self._instrument.make_qty(
            f"{abs(delta):.{int(self._instrument.size_precision)}f}"
        )
        if float(qty) <= 0.0:
            return
        side = OrderSide.BUY if delta > 0.0 else OrderSide.SELL
        order = self.order_factory.market(self._instrument_id, side, qty)
        client_order_id = str(order.client_order_id)
        record = {
            "client_order_id": client_order_id,
            "timestamp_ms": ts_ms,
            "execution_time_ms": int(execution_time_ms),
            "target": float(target),
            "current_qty": float(self._net_qty),
            "delta_qty": float(delta),
            "desired_qty": float(self._net_qty + delta),
            "price": price,
            "side": "BUY" if delta > 0.0 else "SELL",
            "quantity": float(abs(delta)),
        }
        self.orders.append(record)
        self.submit_order(order)

    def on_trade_tick(self, tick: TradeTick) -> None:
        if tick.instrument_id != self._instrument_id:
            return
        ts_ms = int(tick.ts_event) // 1_000_000
        if ts_ms < self._replay_start_ms:
            return
        if not self._started:
            self._started = True
            if self._initial_target != 0.0:
                self._rebalance(
                    self._initial_target,
                    self._replay_start_ms,
                    tick,
                    record_zero_skip=False,
                )
            elif self._flatten_at_ms is None or ts_ms < self._flatten_at_ms:
                pass
        while self._next_due < len(self._rows):
            row = self._rows[self._next_due]
            if row.execution_time_ms > ts_ms:
                break
            self._next_due += 1
            self._rebalance(
                float(row.target),
                row.execution_time_ms,
                tick,
                record_zero_skip=True,
            )
        if self._flatten_at_ms is not None and ts_ms >= self._flatten_at_ms and not self._flattened:
            self._flattened = True
            self._rebalance(
                0.0,
                self._flatten_at_ms,
                tick,
                record_zero_skip=False,
            )

    def on_order_filled(self, event) -> None:
        price = float(event.last_px)
        qty = float(event.last_qty)
        is_buy = event.order_side == OrderSide.BUY
        self._net_qty += qty if is_buy else -qty
        self._net_qty = round(self._net_qty, 9)
        commission = getattr(event, "commission", None)
        if commission is not None and hasattr(commission, "as_double"):
            commission_value = float(commission.as_double())
        elif commission is not None:
            try:
                commission_value = float(commission)
            except (TypeError, ValueError):
                commission_value = 0.0
        else:
            commission_value = 0.0
        self.fills.append(
            {
                "client_order_id": str(event.client_order_id),
                "timestamp_ms": int(event.ts_event) // 1_000_000,
                "price": price,
                "quantity": qty,
                "side": "BUY" if is_buy else "SELL",
                "commission_usdt": commission_value,
            }
        )


def sparse_indices_for_day(
    timestamps_ms: np.ndarray,
    required_ms: Iterable[int],
    *,
    include_last: bool = True,
) -> list[int]:
    ts = np.asarray(timestamps_ms, dtype=np.int64)
    if len(ts) == 0:
        return []
    selected: set[int] = set()
    for required in sorted(set(int(x) for x in required_ms)):
        idx = int(np.searchsorted(ts, required, side="left"))
        if idx < len(ts):
            selected.add(idx)
    if include_last:
        selected.add(len(ts) - 1)
    return sorted(selected)
