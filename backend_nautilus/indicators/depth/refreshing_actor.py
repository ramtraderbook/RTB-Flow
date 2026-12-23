"""Actor de refreshing estricto; mismo cálculo para Replay y observación."""
from threading import RLock

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.depth_data import RawL2Snapshot, record_depth_publication
from backend_nautilus.indicators.depth.pulling_actor import _book
from backend_nautilus.indicators.depth.refreshing_detector import RawRefreshingDetector
from backend_nautilus.registry.adapter import RegistryAdapter

KEYS = ('refreshing_levels', 'refreshing_active', 'refreshing_side')


class RefreshingActor(Actor):
    """Publica sólo refreshing; el lock no garantiza orden entre fuentes."""

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId, *,
                 max_trades: int = 10000) -> None:
        super().__init__()
        if not isinstance(instrument_id, InstrumentId):
            raise ValueError('instrument_id required')
        self._registry = registry
        self._instrument_id = instrument_id
        self._detector = RawRefreshingDetector(max_trades=max_trades)
        self._lock = RLock()
        self._disabled = False

    def _unknown(self) -> None:
        self._detector.reset()
        for key in KEYS:
            self._registry.set(key, None)

    def disable(self) -> None:
        """Invalida y bloquea nuevas publicaciones hasta otro on_start."""
        with self._lock:
            self._disabled = True
            self._unknown()

    def on_start(self) -> None:
        with self._lock:
            self._disabled = False
            self._unknown()
        self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)
        self.subscribe_trade_ticks(self._instrument_id)

    def on_stop(self) -> None:
        self.disable()
        self.unsubscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)
        self.unsubscribe_trade_ticks(self._instrument_id)

    def on_trade_tick(self, tick: TradeTick) -> None:
        if not isinstance(tick, TradeTick) or tick.instrument_id != self._instrument_id:
            return
        with self._lock:
            if self._disabled:
                return
            try:
                timestamp_ms = tick.ts_event / 1_000_000
                previous = self._detector.get_state().timestamp_ms
                if previous is not None and timestamp_ms <= previous:
                    raise ValueError('trade arrived after its snapshot')
                side = {AggressorSide.BUYER: 'buy', AggressorSide.SELLER: 'sell'}.get(tick.aggressor_side)
                self._detector.add_trade(timestamp_ms,
                                         float(tick.price), float(tick.size), side)
            except (TypeError, ValueError, OverflowError):
                self._unknown()

    def on_data(self, data: object) -> None:
        if not isinstance(data, RawL2Snapshot) or data.instrument_id != self._instrument_id:
            return
        with self._lock:
            if self._disabled:
                return
            try:
                if not all(isinstance(flag, bool) for flag in (data.gap, data.no_data, data.reseed)):
                    raise ValueError('invalid snapshot flags')
                if data.gap or data.no_data or data.reseed:
                    self._unknown()
                    return
                state = self._detector.process_snapshot(
                    data.ts_event / 1_000_000,
                    _book(data.bid_prices, data.bid_qtys), _book(data.ask_prices, data.ask_qtys))
                if state.active is None:
                    # Preserve the core's seed; do not reset after a valid seed.
                    for key in KEYS:
                        self._registry.set(key, None)
                    return
                sides = {level.side for level in state.levels}
                direction = next(iter(sides)).upper() if len(sides) == 1 else None
                levels = [dict(price=level.price, side=level.side,
                               count=level.cycles_in_window, last_seen=level.last_refill_ms / 1000)
                          for level in state.levels]
                for key, value in zip(KEYS, (levels, state.active, direction)):
                    self._registry.set(key, value)
                record_depth_publication(self._registry, "RefreshingActor")
            except (TypeError, ValueError, OverflowError):
                self._unknown()
