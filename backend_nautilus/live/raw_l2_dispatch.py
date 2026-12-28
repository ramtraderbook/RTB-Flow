"""Entrega raw-L2 acotada al loop propietario; nunca ejecuta órdenes."""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from threading import RLock
from typing import Any, Callable

from backend_nautilus.backtest.actor_planner import _LAYERING_ACTOR_KEYS


class OwnerLoopSnapshotDispatcher:
    """Serializa entrega/cierre; invalida en el loop ante pérdida o fallo."""

    def __init__(self, loop: asyncio.AbstractEventLoop, on_snapshot: Callable,
                 on_failure: Callable, *, max_pending: int = 32) -> None:
        if loop is None or loop.is_closed():
            raise ValueError('an open owning loop is required')
        if type(max_pending) is not int or max_pending <= 0:
            raise ValueError('max_pending must be a positive integer')
        self._loop = loop
        self._callback = on_snapshot
        self._on_failure = on_failure
        self._max_pending = max_pending
        self._pending = 0
        self._closed = False
        self._failure: str | None = None
        self._notified = False
        self._lock = RLock()

    def submit(self, snapshot: Any) -> bool:
        """Productor: agenda sin publicar; una pérdida deshabilita la entrega."""
        with self._lock:
            if self._closed:
                return False
            if self._pending >= self._max_pending:
                self._closed = True
                self._failure = 'raw L2 owning-loop backlog exceeded'
                # Existing pending callbacks invalidate on the owning loop,
                # before attempting any further actor delivery.
                return False
            self._pending += 1
            try:
                self._loop.call_soon_threadsafe(self._run, snapshot)
            except RuntimeError:
                self._pending -= 1
                self._closed = True
                self._failure = 'raw L2 owning loop unavailable'
                # A closed loop cannot publish safely; never fall back to
                # producer-thread registry writes or start/stop a trading node.
                logging.getLogger('live.raw_l2_dispatch').error(self._failure)
                return False
            return True

    def _notify_failure(self) -> None:
        if self._failure is not None and not self._notified:
            self._notified = True
            self._on_failure(self._failure)

    def _run(self, snapshot: Any) -> None:
        with self._lock:
            self._pending -= 1
            if self._closed:
                self._notify_failure()
                return
            try:
                self._callback(snapshot)
            except Exception as exc:
                self._closed = True
                self._failure = f'raw L2 callback failed: {type(exc).__name__}'
                self._notify_failure()

    def close(self) -> None:
        """Espera al callback en curso y suprime los pendientes, sin publicar."""
        with self._lock:
            self._closed = True
            self._failure = None


def create_layering_dispatcher(node: Any, actor: Any, registry: Any, log: Any,
                              *, max_pending: int = 32) -> OwnerLoopSnapshotDispatcher:
    """Usa la API pública del nodo; no llama actores inactivos ni cierra posiciones."""
    def deliver(snapshot: Any) -> None:
        if actor.is_running:
            actor.on_data(snapshot)

    def invalidate(reason: str) -> None:
        for key in sorted(_LAYERING_ACTOR_KEYS):
            registry.set(key, None)
        log.error('Raw-L2 actor delivery disabled until session restart: %s', reason)

    return OwnerLoopSnapshotDispatcher(node.get_event_loop(), deliver, invalidate,
                                       max_pending=max_pending)


# ── Live paper depth delivery: newest-book coalescing, bounded and visible ──

# Overload yield between delivered snapshots (owner-loop seconds). A tiny delay
# instead of an immediate callback lets trades, quotes and order/exit events in
# the same ready/timer queue run before the next newest-book delivery.
_DRAIN_YIELD_DELAY_S: float = 0.005

class _DepthDispatchContext:
    """Read-only view passed to the owner-loop depth callback."""

    __slots__ = (
        "skipped_total", "processed", "consecutive_skips", "lagging",
        "max_skips_before_hold", "mark_price_ts_ms", "_dispatcher",
    )

    def __init__(self, dispatcher: "LiveDepthDispatcher", *, skipped_total: int,
                 processed: int, consecutive_skips: int, lagging: bool,
                 mark_price_ts_ms: int | None = None) -> None:
        self._dispatcher = dispatcher
        self.skipped_total = skipped_total
        self.processed = processed
        self.consecutive_skips = consecutive_skips
        self.lagging = lagging
        self.mark_price_ts_ms = mark_price_ts_ms
        self.max_skips_before_hold = dispatcher._max_skips_before_hold

    def is_superseded(self) -> bool:
        return self._dispatcher.has_pending()

    def stats(self) -> dict[str, Any]:
        return self._dispatcher.stats()


class LiveDepthDispatcher:
    """Bounded newest-book dispatcher for live paper L2 depth.

    Producer threads never call actors or write the registry.  Only one
    pending payload is retained: a newer snapshot replaces the pending one,
    increments the skipped counter and, past the stated lag limit, marks the
    book lagging so the callback can hold depth decisions.  There is never an
    unbounded queue.  Overflow is impossible; callback failure latches the
    dispatcher off until session restart and invalidates the depth keys.
    """

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        on_snapshot: Callable[[Any, float, _DepthDispatchContext], None],
        *,
        on_state: Callable[[str, str], None] | None = None,
        on_failure: Callable[[str], None] | None = None,
        max_skips_before_hold: int = 3,
        deliver_all: bool = False,
    ) -> None:
        if loop is None or loop.is_closed():
            raise ValueError("an open owning loop is required")
        if type(max_skips_before_hold) is not int or max_skips_before_hold < 1:
            raise ValueError("max_skips_before_hold must be a positive integer")
        self._loop = loop
        self._callback = on_snapshot
        self._on_state = on_state
        self._on_failure = on_failure
        self._max_skips_before_hold = max_skips_before_hold
        self._deliver_all = bool(deliver_all)
        self._lock = RLock()
        self._pending: tuple[Any, float, int | None] | None = None
        self._queue: deque[tuple[Any, float, int | None]] = deque()
        self._scheduled = False
        self._closed = False
        self._failure: str | None = None
        self._notified = False
        self._processed = 0
        self._skipped_total = 0
        self._consecutive_skips = 0
        self._lagging = False

    def submit(
        self, snapshot: Any, mark_price: float = 0.0,
        mark_price_ts_ms: int | None = None,
    ) -> bool:
        schedule = False
        with self._lock:
            if self._closed:
                return False
            if self._deliver_all:
                # Fidelity (T40): every snapshot reaches the actors in order.
                # A backlog is kept in FIFO order; only the strategy evaluation
                # of a superseded snapshot may be skipped (see _drain).
                self._queue.append((snapshot, mark_price, mark_price_ts_ms))
                if not self._scheduled:
                    self._scheduled = True
                    schedule = True
            else:
                if self._pending is not None:
                    self._skipped_total += 1
                    self._consecutive_skips += 1
                    if self._consecutive_skips >= self._max_skips_before_hold:
                        self._lagging = True
                    # A3-005: newest-book coalescing must not hide a skipped gap,
                    # missing seed or reference reseed.  Carry those flags forward
                    # onto the delivered newest snapshot; one suspect sample keeps
                    # decisions held until a clean snapshot arrives.
                    previous = self._pending[0]
                    for flag in ("gap", "no_data", "reseed"):
                        if getattr(previous, flag, False) and not getattr(snapshot, flag, False):
                            try:
                                setattr(snapshot, flag, True)
                            except Exception:
                                pass
                    self._pending = (snapshot, mark_price, mark_price_ts_ms)
                    return True
                self._pending = (snapshot, mark_price, mark_price_ts_ms)
                if not self._scheduled:
                    self._scheduled = True
                    schedule = True
        if schedule:
            try:
                self._loop.call_soon_threadsafe(self._drain)
            except RuntimeError:
                with self._lock:
                    self._pending = None
                    self._queue.clear()
                    self._scheduled = False
                    self._closed = True
                    self._failure = "raw L2 owning loop unavailable"
                self._notify_failure()
                return False
        return True

    def submit_feed_state(self, kind: str, detail: str = "") -> bool:
        """Schedule a feed status transition on the owner loop (bounded)."""
        with self._lock:
            if self._closed:
                return False
        try:
            self._loop.call_soon_threadsafe(self._run_feed_state, kind, detail)
        except RuntimeError:
            return False
        return True

    def _run_feed_state(self, kind: str, detail: str) -> None:
        with self._lock:
            if self._closed:
                return
            callback = self._on_state
        if callback is not None:
            try:
                callback(kind, detail)
            except Exception:
                self._latch_failure(f"raw L2 state callback failed: {kind}")

    def has_pending(self) -> bool:
        with self._lock:
            if self._deliver_all:
                return bool(self._queue)
            return self._pending is not None

    def stats(self) -> dict[str, Any]:
        with self._lock:
            pending = (
                len(self._queue) if self._deliver_all
                else (1 if self._pending is not None else 0)
            )
            return {
                "processed": self._processed,
                "skipped_total": self._skipped_total,
                "consecutive_skips": self._consecutive_skips,
                "pending": pending,
                "lagging": self._lagging,
                "max_skips_before_hold": self._max_skips_before_hold,
                "closed": self._closed,
                "failure": self._failure,
            }

    def _drain(self) -> None:
        if self._deliver_all:
            self._drain_all()
            return
        with self._lock:
            if self._closed:
                self._scheduled = False
                self._pending = None
                self._notify_failure()
                return
            if self._pending is None:
                self._scheduled = False
                return
            snapshot, mark_price, mark_price_ts_ms = self._pending
            self._pending = None
            ctx = _DepthDispatchContext(
                self,
                skipped_total=self._skipped_total,
                processed=self._processed,
                consecutive_skips=self._consecutive_skips,
                lagging=self._lagging,
                mark_price_ts_ms=mark_price_ts_ms,
            )
        try:
            self._callback(snapshot, mark_price, ctx)
        except Exception as exc:
            self._latch_failure(f"raw L2 callback failed: {type(exc).__name__}")
            return
        notify_lag_clear = False
        has_pending = False
        with self._lock:
            self._processed += 1
            if self._pending is None:
                self._consecutive_skips = 0
                if self._lagging:
                    self._lagging = False
                    notify_lag_clear = True
                self._scheduled = False
            else:
                has_pending = True
        if notify_lag_clear and self._on_state is not None:
            try:
                self._on_state("lag_cleared", "")
            except Exception:
                self._latch_failure("raw L2 state callback failed: lag_cleared")
                return
        if has_pending:
            # Give the owner loop a turn between snapshots so trades, quotes and
            # order/exit events are served before the next newest-book delivery.
            try:
                self._loop.call_later(_DRAIN_YIELD_DELAY_S, self._drain)
            except RuntimeError:
                self._latch_failure("raw L2 owning loop unavailable")

    def _drain_all(self) -> None:
        with self._lock:
            if self._closed:
                self._scheduled = False
                self._queue.clear()
                self._notify_failure()
                return
            if not self._queue:
                self._scheduled = False
                return
            snapshot, mark_price, mark_price_ts_ms = self._queue.popleft()
            has_pending = bool(self._queue)
            if has_pending:
                self._consecutive_skips += 1
                if self._consecutive_skips >= self._max_skips_before_hold:
                    self._lagging = True
            ctx = _DepthDispatchContext(
                self,
                skipped_total=self._skipped_total,
                processed=self._processed,
                consecutive_skips=self._consecutive_skips,
                lagging=self._lagging,
                mark_price_ts_ms=mark_price_ts_ms,
            )
        try:
            self._callback(snapshot, mark_price, ctx)
        except Exception as exc:
            self._latch_failure(f"raw L2 callback failed: {type(exc).__name__}")
            return
        notify_lag_clear = False
        with self._lock:
            self._processed += 1
            if not self._queue:
                self._consecutive_skips = 0
                if self._lagging:
                    self._lagging = False
                    notify_lag_clear = True
                self._scheduled = False
            else:
                # This snapshot was superseded for strategy evaluation only;
                # its depth actors already received it.  Count the skipped
                # evaluation and keep FIFO order.
                self._skipped_total += 1
        if notify_lag_clear and self._on_state is not None:
            try:
                self._on_state("lag_cleared", "")
            except Exception:
                self._latch_failure("raw L2 state callback failed: lag_cleared")
                return
        with self._lock:
            still_pending = bool(self._queue) and not self._closed
        if still_pending:
            # Yield between every queued snapshot so timers (time stop,
            # stops, closes) and market events are served during a backlog.
            # A zero-delay timer still gives the loop a full turn without
            # adding 5 ms of idle time per queued 100 ms snapshot.
            try:
                self._loop.call_later(0.0, self._drain)
            except RuntimeError:
                self._latch_failure("raw L2 owning loop unavailable")

    def _latch_failure(self, reason: str) -> None:
        with self._lock:
            self._closed = True
            self._scheduled = False
            self._pending = None
            self._queue.clear()
            self._failure = reason
        self._notify_failure()

    def _notify_failure(self) -> None:
        with self._lock:
            reason = self._failure
            should = reason is not None and not self._notified
            if should:
                self._notified = True
            callback = self._on_failure
        if should and callback is not None:
            try:
                callback(reason)
            except Exception:
                logging.getLogger("live.raw_l2_dispatch").exception(
                    "raw L2 failure callback failed",
                )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._pending = None
            self._queue.clear()
            self._failure = None


def create_live_depth_dispatcher(
    node: Any, session: Any, registry: Any, log: Any, *,
    max_skips_before_hold: int = 3,
) -> LiveDepthDispatcher:
    """Create the owner-loop dispatcher for a live paper depth session."""
    def deliver(snapshot: Any, mark_price: float, ctx: _DepthDispatchContext) -> None:
        session.process_snapshot(
            snapshot, mark_price,
            mark_price_ts_ms=ctx.mark_price_ts_ms,
            lagging=ctx.lagging, superseded=ctx.is_superseded, stats=ctx.stats(),
        )

    def on_state(kind: str, detail: str) -> None:
        session.on_feed_state(kind, detail)

    def on_failure(reason: str) -> None:
        log.error("Raw-L2 actor delivery disabled until session restart: %s", reason)
        session.on_feed_state("failure", reason)

    dispatcher = LiveDepthDispatcher(
        node.get_event_loop(), deliver, on_state=on_state, on_failure=on_failure,
        max_skips_before_hold=max_skips_before_hold, deliver_all=True,
    )
    try:
        session.attach_dispatcher(dispatcher)
    except Exception:
        pass
    return dispatcher
