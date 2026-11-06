"""Entrega raw-L2 acotada al loop propietario; nunca ejecuta órdenes."""
from __future__ import annotations

import asyncio
import logging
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
