"""Alineación Binance Futures. Solo muta en el loop Data, sin awaits."""
from collections import deque
from collections.abc import Callable
from math import isfinite
from typing import Any

from backend.engine.dom import DOMProcessor

DepthFrame = dict[str, Any]
DepthSnapshot = tuple[int, dict[float, float], dict[float, float]]


class DepthAlignment:
    """Publica un segmento solo después de comprobar el puente REST/WS."""

    def __init__(self, dom: DOMProcessor, publish: Callable[[DepthFrame, bool], None],
                 *, buffer_limit: int = 512, level_limit: int = 50_000) -> None:
        self.dom = dom
        self.publish = publish
        self.buffer_limit = buffer_limit
        self.level_limit = level_limit
        self._buffer: deque[DepthFrame] = deque()
        self._candidate: DepthSnapshot | None = None
        self._generation = 0
        self._closed_through = 0
        self._revision = 0
        self._last_u = 0
        self._last_ts = 0

    @property
    def request_ticket(self) -> int | None:
        if self._buffer and self._candidate is None and not self.dom.is_book_valid():
            return self._revision
        return None

    def _cut(self, reason: str) -> None:
        self._revision += 1
        self._candidate = None
        self._buffer.clear()
        self.dom.invalidate_book(reason)

    def transport_closed(self, generation: int) -> None:
        self._closed_through = max(self._closed_through, generation)
        if self._generation <= generation:
            self._cut("transporte WS cerrado")

    def transport_loss(self, generation: int) -> bool:
        if generation < self._generation or generation <= self._closed_through:
            return False
        self._cut("pérdida en cola WS depth")
        return True

    def on_depth(self, frame: DepthFrame) -> None:
        generation = frame["source_generation"]
        if generation <= self._closed_through or generation < self._generation:
            return
        if generation != self._generation:
            self._generation = generation
            self._cut("nueva generación WS")
        first, final, prev = (frame[k] for k in ("first_update_id", "final_update_id", "prev_final_update_id"))
        ts = frame["timestamp"]
        if not (0 < first <= final and 0 <= prev < final and ts > 0) or any(
            not isfinite(p) or p <= 0 or not isfinite(q) or q < 0
            for side in ("bids", "asks") for p, q in frame[side]
        ):
            self._cut("diff WS inválido")
            return
        if final <= self._last_u:
            return
        if ts < self._last_ts:
            self._cut("timestamp WS regresivo")
            return
        if self.dom.is_book_valid():
            if self.dom.apply_depth_update(frame):
                self._publish(frame, seed=False)
                return
            self._cut("gap WS depth")
        if self._buffer:
            tail = self._buffer[-1]
            if final <= tail["final_update_id"]:
                return
            if prev != tail["final_update_id"] or ts < tail["timestamp"]:
                self._cut("gap WS durante alineación")
        if len(self._buffer) >= self.buffer_limit:
            self._cut("buffer de alineación depth agotado")
        self._buffer.append(frame)
        self._try_bridge()

    def complete(self, ticket: int, snapshot: DepthSnapshot) -> None:
        if ticket != self.request_ticket or snapshot[0] <= self._last_u:
            return
        self._candidate = snapshot
        self._try_bridge()

    def _try_bridge(self) -> None:
        if self._candidate is None:
            return
        last_u, bids, asks = self._candidate
        while self._buffer and self._buffer[0]["final_update_id"] < last_u:
            self._buffer.popleft()
        if not self._buffer:
            return
        bridge = self._buffer[0]
        if bridge["first_update_id"] > last_u:
            # No saltar el primer evento por encima del snapshot. Otro REST
            # puede cubrirlo, sin inventar ningún predecesor.
            self._candidate = None
            return
        self._buffer.popleft()
        self._candidate = None
        self.dom.install_aligned_book(bids, asks, bridge)
        self._publish(bridge, seed=True)
        while self._buffer:
            frame = self._buffer.popleft()
            if not self.dom.apply_depth_update(frame):
                self._cut("gap en replay de alineación")
                return
            self._publish(frame, seed=False)

    def _publish(self, frame: DepthFrame, *, seed: bool) -> None:
        if self.dom.book_level_count > self.level_limit:
            # Sin eviction silencioso: el próximo libro necesita otro puente.
            self._cut("límite de niveles DOM alcanzado")
            return
        self._last_u = frame["final_update_id"]
        self._last_ts = frame["timestamp"]
        try:
            self.publish(frame, seed)
        except Exception:
            # No retomar una cola parcialmente publicada desde un book válido.
            self._cut("error publicando depth alineado")
            raise
