"""Observación privada de refreshing: callbacks, sin nodo ni órdenes."""
import asyncio
from copy import deepcopy
from threading import Event

from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.refreshing_actor import KEYS, RefreshingActor
from backend_nautilus.live.raw_l2_dispatch import OwnerLoopSnapshotDispatcher
from backend_nautilus.registry.adapter import RegistryAdapter


class RefreshingObserver:
    """Serializa ambas fuentes en una cola; no inventa orden del exchange.

    El host conecta callbacks tipados y llama source_unavailable ante pérdida
    o staleness de cualquiera de las fuentes. No abre conexiones ni se arma
    automáticamente. Tras una pérdida se necesita una instancia nueva.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, instrument_id: InstrumentId, *,
                 max_pending: int = 32) -> None:
        self._loop = loop
        self._closed = Event()
        self._registry = RegistryAdapter()
        self._actor = RefreshingActor(self._registry, instrument_id)
        self._dispatcher = OwnerLoopSnapshotDispatcher(
            loop, self._deliver, self._failure, max_pending=max_pending)

    def _deliver(self, item: tuple[str, object]) -> None:
        if self._closed.is_set():
            return
        kind, event = item
        if kind == 'trade':
            self._actor.on_trade_tick(event)
        else:
            self._actor.on_data(event)

    def _failure(self, reason: str) -> None:
        self._closed.set()
        self._actor.disable()  # Dispatcher calls this on the owning loop only.

    def _submit(self, kind: str, event: object) -> bool:
        if self._closed.is_set():
            return False
        accepted = self._dispatcher.submit((kind, event))
        if not accepted:
            # Closed loops cannot deliver invalidation: hide the private view
            # immediately without any producer-thread registry publication.
            self._closed.set()
        return accepted

    def submit_trade(self, tick: TradeTick) -> bool:
        return self._submit('trade', tick)

    def submit_snapshot(self, snapshot: RawL2Snapshot) -> bool:
        return self._submit('depth', snapshot)

    def source_unavailable(self) -> None:
        """Pérdida de cualquiera de las fuentes: bloqueo hasta nueva instancia."""
        self._closed.set()
        self._dispatcher.close()

    def close(self) -> None:
        self.source_unavailable()

    def get_indicators(self) -> dict:
        """Copia privada; lectura activa fuera del loop propietario es un error."""
        if self._closed.is_set():
            return dict.fromkeys(KEYS)
        try:
            owner = asyncio.get_running_loop()
        except RuntimeError:
            owner = None
        if owner is not self._loop:
            raise RuntimeError('refreshing observer reads require the owning loop')
        return deepcopy({key: self._registry.get(key) for key in KEYS})
