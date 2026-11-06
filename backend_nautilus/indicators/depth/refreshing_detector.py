"""Núcleo serial de refreshing; no publica claves ni se conecta a actores."""
from collections import deque
from dataclasses import dataclass

from backend_nautilus.indicators.depth.raw_book_tracker import RawBookTracker

REFILL_WINDOW_MS = 5000
CONFIRMATION_WINDOW_MS = 60000
CONFIRMATION_MIN_CYCLES = 3
INACTIVITY_MS = 120000


@dataclass(frozen=True)
class RefreshingLevel:
    price: float
    side: str
    cycles_in_window: int
    last_refill_ms: int | float


@dataclass(frozen=True)
class RefreshingState:
    status: str
    timestamp_ms: int | float | None
    levels: tuple[RefreshingLevel, ...] = ()

    @property
    def active(self) -> bool | None:
        return bool(self.levels) if self.status == 'ready' else None


class RawRefreshingDetector:
    """Consumidor serial de trades/snapshots; el adaptador futuro debe serializarlos.

    RawBookTracker valida y atribuye ejecuciones con su umbral existente del 80%.
    No infiere identidad de órdenes, icebergs, colas ni fidelidad de fills.
    """

    def __init__(self, max_trades: int = 10000) -> None:
        self._tracker = RawBookTracker(max_trades=max_trades)
        self.reset()

    def _clear_detection(self) -> None:
        self._pending: dict[tuple[str, float], int | float] = {}
        self._refills: dict[tuple[str, float], deque[int | float]] = {}
        self._confirmed: dict[tuple[str, float], int | float] = {}

    def reset(self) -> None:
        self._tracker.reset()
        self._clear_detection()
        self._state = RefreshingState('no_data', None)

    def _prune(self, now: int | float) -> None:
        for key, executed_at in list(self._pending.items()):
            if now - executed_at >= REFILL_WINDOW_MS:
                del self._pending[key]
        cutoff = now - CONFIRMATION_WINDOW_MS
        for key, refills in list(self._refills.items()):
            while refills and refills[0] < cutoff:
                refills.popleft()
            if not refills:
                del self._refills[key]
        for key, last_refill in list(self._confirmed.items()):
            if now - last_refill > INACTIVITY_MS:
                del self._confirmed[key]

    def get_state(self) -> RefreshingState:
        return self._state

    def add_trade(self, timestamp_ms: int | float, price: float,
                  quantity: float, aggressor: str) -> None:
        try:
            self._tracker.add_trade(timestamp_ms, price, quantity, aggressor)
        except ValueError:
            self.reset()
            self._state = RefreshingState('invalid', None)
            raise

    def process_snapshot(self, timestamp_ms: int | float, bids: dict, asks: dict,
                         *, gap: bool = False, no_data: bool = False) -> RefreshingState:
        result = self._tracker.process_snapshot(timestamp_ms, bids, asks, gap, no_data)
        if result.status != 'ready':
            # Conservar el seed del tracker, pero jamás la evidencia anterior.
            self._clear_detection()
            self._state = RefreshingState(result.status, result.timestamp_ms)
            return self._state

        now = result.timestamp_ms
        assert now is not None  # Invariante del resultado ready validado.
        self._prune(now)
        for change in result.changes:
            key = (change.side, change.price)
            if change.change_type == 'EXECUTION':
                # Varias ejecuciones antes de reponer siguen siendo un ciclo.
                self._pending[key] = now
            elif change.change_type in ('STACKING', 'NEW_LEVEL'):
                executed_at = self._pending.pop(key, None)
                if executed_at is None:
                    continue
                refills = self._refills.setdefault(key, deque())
                refills.append(now)
                if len(refills) >= CONFIRMATION_MIN_CYCLES or key in self._confirmed:
                    self._confirmed[key] = now

        levels = tuple(
            RefreshingLevel(price, side, len(self._refills.get((side, price), ())), last)
            for (side, price), last in sorted(self._confirmed.items())
        )
        self._state = RefreshingState('ready', now, levels)
        return self._state
