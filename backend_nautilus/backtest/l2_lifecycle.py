"""Fresh-state lifecycle for gap-aware L2 replay segments."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable


@dataclass(frozen=True)
class L2Segment:
    """A declared continuous segment expressed in exchange milliseconds."""
    segment_id: str
    start_ms: int
    end_ms: int

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


@dataclass
class SegmentExecutionState:
    """All mutable execution objects that must be fresh for one segment."""
    engine: Any
    venue: Any
    actors: list[Any]
    strategy: Any
    ledger: Any


@dataclass(frozen=True)
class SegmentLifecycleResult:
    """Deterministic segment facts reserved for WU2C aggregation/metadata."""
    segment_id: str
    eligible: bool
    duration_ms: int
    reason: str | None
    censored_orders: int = 0
    censored_positions: int = 0
    contained_trades: int = 0
    contained_pnl: float = 0.0
    trades: tuple[dict[str, Any], ...] = ()


def _timestamp_ms(trade: dict[str, Any], prefix: str) -> int | None:
    """Normalize native nanoseconds and legacy millisecond ledger fields."""
    value = trade.get(f"{prefix}_ts", trade.get(f"{prefix}_time"))
    if value is None:
        return None
    value = int(value)
    return value // 1_000_000 if abs(value) >= 100_000_000_000_000 else value


def _contained(trades: Iterable[dict[str, Any]], segment: L2Segment) -> tuple[dict[str, Any], ...]:
    """Keep only real closes whose complete lifecycle lies in this segment."""
    return tuple(
        trade for trade in trades
        if trade.get("status") == "CLOSED"
        and (entry_ms := _timestamp_ms(trade, "entry")) is not None
        and (exit_ms := _timestamp_ms(trade, "exit")) is not None
        and segment.start_ms <= entry_ms <= segment.end_ms
        and segment.start_ms <= exit_ms <= segment.end_ms
    )


def censor_l2_segment_boundary(strategy: Any) -> dict[str, int]:
    """Cancel native orders and censor state without submitting a boundary close."""
    orders = list(strategy.cache.orders_open())
    for order in orders:
        strategy.cancel_order(order)
    return {
        "censored_orders": len(orders),
        "censored_positions": int(
            getattr(strategy, "_current_position", None) is not None
            or getattr(strategy, "_native_open_trade", None) is not None
        ),
    }


def run_l2_segments(
    segments: Iterable[L2Segment], *, warmup_ms: int, safety_margin_ms: int,
    make_state: Callable[[], SegmentExecutionState],
    replay: Callable[[SegmentExecutionState, L2Segment], Iterable[dict[str, Any]]],
    on_dispose: Callable[[L2Segment, SegmentExecutionState], None] | None = None,
) -> list[SegmentLifecycleResult]:
    """Replay eligible ranges with no engine, venue, actor, strategy, or ledger reuse."""
    if not 0 <= warmup_ms <= 604_800_000 or not 0 <= safety_margin_ms <= 3_600_000:
        raise ValueError("L2 warmup or safety margin is outside declared bounds")
    minimum = warmup_ms + safety_margin_ms
    results: list[SegmentLifecycleResult] = []
    seen_state_objects: set[int] = set()
    for segment in segments:
        duration = segment.duration_ms
        if duration < 0:
            raise ValueError(f"segment {segment.segment_id} ends before it starts")
        if duration < minimum:
            results.append(SegmentLifecycleResult(
                segment.segment_id, False, duration,
                "duration_below_warmup_plus_margin",
            ))
            continue
        state = make_state()
        if not isinstance(state, SegmentExecutionState):
            raise TypeError("L2 segment factory must return SegmentExecutionState")
        state_objects = (state.engine, state.venue, *state.actors, state.strategy, state.ledger)
        if any(id(item) in seen_state_objects for item in state_objects):
            raise RuntimeError("L2 segment factory reused mutable execution state")
        seen_state_objects.update(id(item) for item in state_objects)
        trades: tuple[dict[str, Any], ...] = ()
        censorship: dict[str, int] = {"censored_orders": 0, "censored_positions": 0}
        try:
            trades = _contained(replay(state, segment), segment)
        finally:
            try:
                censorship = state.strategy.censor_l2_segment_boundary()
            finally:
                try:
                    state.engine.end()
                finally:
                    state.engine.dispose()
                    if on_dispose is not None:
                        on_dispose(segment, state)
        results.append(SegmentLifecycleResult(
            segment.segment_id, True, duration, None,
            int(censorship["censored_orders"]), int(censorship["censored_positions"]),
            len(trades), sum(float(trade.get("pnl_net") or 0.0) for trade in trades), trades,
        ))
    return results




