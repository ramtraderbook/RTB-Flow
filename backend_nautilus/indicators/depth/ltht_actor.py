"""Standalone raw-L2 LTHT observations; SCREENING-only, non-promotable."""
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType
from nautilus_trader.model.identifiers import InstrumentId

from backend.indicators.depth.ltht import _classify_persistence
from backend_nautilus.data.depth_data import RawL2Snapshot, record_depth_publication
from backend_nautilus.indicators.depth.pulling_actor import _book
from backend_nautilus.indicators.depth.raw_wall_tracker import RawWallTracker
from backend_nautilus.registry.adapter import RegistryAdapter

KEYS = ('ltht_bid_levels', 'ltht_ask_levels', 'stht_bid_levels', 'stht_ask_levels',
        'ltht_count_bid', 'ltht_count_ask', 'ltht_nearest_bid', 'ltht_nearest_ask',
        'channeling_active', 'channeling_high', 'channeling_low', 'channeling_range')


class LTHTActor(Actor):
    """Clasifica la persistencia observada con tiempo del exchange."""

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId) -> None:
        super().__init__()
        if not isinstance(instrument_id, InstrumentId):
            raise ValueError('instrument_id required')
        self._registry = registry
        self._instrument_id = instrument_id
        self._tracker = RawWallTracker()

    def on_start(self) -> None:
        self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)

    def on_stop(self) -> None:
        self.unsubscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)
        self._tracker.reset()
        self._publish({})

    def _publish(self, values: dict[str, Any]) -> None:
        for key in KEYS:
            self._registry.set(key, values.get(key))

    def on_data(self, data: Any) -> None:
        if not isinstance(data, RawL2Snapshot) or data.instrument_id != self._instrument_id:
            return
        try:
            if not all(isinstance(flag, bool) for flag in (data.gap, data.no_data, data.reseed)):
                raise ValueError('invalid snapshot flags')
            if data.gap or data.no_data or data.reseed:
                bids, asks = {}, {}
            else:
                bids = _book(data.bid_prices, data.bid_qtys)
                asks = _book(data.ask_prices, data.ask_qtys)
            result = self._tracker.update(data.ts_event / 1_000_000, bids, asks,
                                          gap=data.gap or data.reseed, no_data=data.no_data)
        except (TypeError, ValueError, OverflowError):
            self._tracker.reset()
            self._publish({})
            return
        if result.status != 'ready':
            self._publish({})
            return
        levels = {'ltht_bid_levels': [], 'ltht_ask_levels': [],
                  'stht_bid_levels': [], 'stht_ask_levels': []}
        for wall in result.walls:
            duration = wall.lifetime_ms / 1000
            classification = _classify_persistence(duration)
            if classification == 'VERY_SHORT':
                continue
            prefix = 'stht' if classification == 'STHT' else 'ltht'
            levels[f'{prefix}_{wall.side}_levels'].append({
                'price': wall.price, 'qty': wall.qty, 'duration_s': duration,
                'classification': classification, 'first_seen': wall.first_seen_ms / 1000,
                'peak_qty': wall.peak_qty,
            })
        bid, ask = levels['ltht_bid_levels'], levels['ltht_ask_levels']
        active = bool(bid and ask)
        high = ask[0]['price'] if active else None
        low = bid[0]['price'] if active else None
        self._publish({**levels, 'ltht_count_bid': len(bid), 'ltht_count_ask': len(ask),
                       'ltht_nearest_bid': bid[0] if bid else None,
                       'ltht_nearest_ask': ask[0] if ask else None,
                       'channeling_active': active, 'channeling_high': high,
                       'channeling_low': low, 'channeling_range': high - low if active else None})
        record_depth_publication(self._registry, "LTHTActor")
