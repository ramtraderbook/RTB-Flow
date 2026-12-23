"""Raw-L2 flipping actor for Replay; SCREENING-only, non-promotable."""
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType
from nautilus_trader.model.identifiers import InstrumentId

from backend.indicators.depth.flipping import FlippingDetector, FLIP_HISTORY_WINDOW
from backend_nautilus.data.depth_data import RawL2Snapshot, record_depth_publication
from backend_nautilus.indicators.depth.pulling_actor import _book
from backend_nautilus.indicators.depth.raw_wall_tracker import RawWallTracker
from backend_nautilus.registry.adapter import RegistryAdapter

KEYS = ('flipping_detected', 'flipping_last', 'flipping_count_30m',
        'flipping_to_support_count', 'flipping_to_resistance_count',
        'flipping_direction', 'flipping_zones')


class FlippingActor(Actor):
    """Consume snapshots completos en el loop propietario y con tiempo del exchange."""

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId) -> None:
        super().__init__()
        if not isinstance(instrument_id, InstrumentId):
            raise ValueError('instrument_id required')
        self._registry = registry
        self._instrument_id = instrument_id
        self._tracker = RawWallTracker()
        self._detector = FlippingDetector()

    def on_start(self) -> None:
        self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)

    def on_stop(self) -> None:
        self.unsubscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)
        self._reset()

    def _publish(self, values: dict[str, Any]) -> None:
        for key in KEYS:
            self._registry.set(key, values.get(key))

    def _reset(self) -> None:
        self._tracker.reset()
        self._detector = FlippingDetector()
        self._publish({})

    def on_data(self, data: Any) -> None:
        if not isinstance(data, RawL2Snapshot) or data.instrument_id != self._instrument_id:
            return
        try:
            if not all(isinstance(flag, bool) for flag in (data.gap, data.no_data, data.reseed)):
                raise ValueError('invalid snapshot flags')
            if data.gap or data.no_data or data.reseed:
                self._reset()
                return
            bids = _book(data.bid_prices, data.bid_qtys)
            asks = _book(data.ask_prices, data.ask_qtys)
            result = self._tracker.update(data.ts_event / 1_000_000, bids, asks)
            if result.status not in ('seed', 'ready'):
                self._reset()
                return
            now = data.ts_event / 1_000_000_000
            wall_bids = {w.price: w for w in result.walls if w.side == 'bid'}
            wall_asks = {w.price: w for w in result.walls if w.side == 'ask'}
            detector = self._detector
            for side, walls in (('bid', wall_bids), ('ask', wall_asks)):
                for price, wall in walls.items():
                    key = detector._round_price(price)
                    history = detector._wall_history.setdefault(key, [])
                    if not history or history[-1]['side'] != side:
                        history.append({'side': side, 'qty': wall.qty, 'timestamp': now})
            cutoff = now - FLIP_HISTORY_WINDOW
            detector._detect_flips(wall_bids, wall_asks, now, cutoff)
            for key in list(detector._wall_history):
                detector._wall_history[key] = [e for e in detector._wall_history[key]
                                                if e['timestamp'] >= cutoff]
                if not detector._wall_history[key]:
                    del detector._wall_history[key]
            detector._calculate_indicators(now)
            self._publish(detector.get_indicators() if result.status == 'ready' else {})
            if result.status == 'ready':
                record_depth_publication(self._registry, "FlippingActor")
        except (TypeError, ValueError, OverflowError):
            self._reset()
