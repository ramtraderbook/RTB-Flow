"""Experimental typed-Data subscriber; not evidence that a publisher emitted.

Default covers CVD/Delta. Expanded adds OHLCV, PriceLevels, VWAP, Volume,
Trades and aggTrade extras. Other classes/topics are not observed. Metadata:
OHLCV/Volume/Trades use five tf values; PriceLevels uses 5m/15m/1h;
VWAP has none; extras use source vpin or the five timeframes. Install before
construction; close restores constructors. Captures constructor arguments, not
public timestamp accessors. Overlapping observers and unsupported values fail.
"""
import hashlib
import importlib.util
import inspect
import weakref
from pathlib import Path

from nautilus_trader.model.data import DataType
from backend_nautilus.indicators.orderflow.cvd_actor import CVDSnapshot
from backend_nautilus.indicators.orderflow.delta_actor import DeltaSnapshot

_spec = importlib.util.spec_from_file_location('_registry_write_observer_framing', Path(__file__).with_name('registry_write_observer.py'))
_framing = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_framing)
_encode = _framing._encode
_frame = _framing._frame
_TIMEFRAMES = ('5m', '15m', '1h', '4h', '1D')
_CLASSES = (CVDSnapshot, DeltaSnapshot)


class _Observer:
    def __init__(self, bus, expanded=False):
        self._bus = bus
        self._events = []
        self._hash = hashlib.sha256()
        self._handlers = []
        self._originals = {}
        self._captured = {}
        self._closed = False
        try:
            specs = [(cls, 'tf', _TIMEFRAMES) for cls in _CLASSES]
            if expanded:
                from backend_nautilus.indicators.general.ohlcv_actor import OHLCVSnapshot
                from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsSnapshot
                from backend_nautilus.indicators.general.vwap_actor import VWAPSnapshot
                from backend_nautilus.indicators.general.general_accumulators_actor import VolumeSnapshot, TradesSnapshot
                from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import AggTradeOrderFlowExtrasSnapshot
                specs += [(OHLCVSnapshot, 'tf', _TIMEFRAMES),
                          (PriceLevelsSnapshot, 'tf', _TIMEFRAMES[:3]),
                          (VWAPSnapshot, None, (None,)),
                          (VolumeSnapshot, 'tf', _TIMEFRAMES),
                          (TradesSnapshot, 'tf', _TIMEFRAMES),
                          (AggTradeOrderFlowExtrasSnapshot, 'source', ('vpin',) + _TIMEFRAMES)]
            for cls, _, _ in specs:
                original = cls.__new__
                if getattr(original, '_indicator_observer_wrapper', False):
                    raise RuntimeError('overlapping indicator observers are unsupported')
                signature = inspect.signature(original)
                def wrapper(subcls, *args, _original=original, _signature=signature, **kwargs):
                    bound = _signature.bind(subcls, *args, **kwargs)
                    obj = _original(subcls, *args, **kwargs)
                    if expanded and (type(bound.arguments['ts_event']) is not int or type(bound.arguments['ts_init']) is not int):
                        raise TypeError('unsupported constructor timestamps')
                    identity = id(obj)
                    def cleanup(ref, identity=identity):
                        entry = self._captured.get(identity)
                        if entry is not None and entry[0] is ref:
                            self._captured.pop(identity, None)
                    ref = weakref.ref(obj, cleanup)
                    self._captured[identity] = (ref, bound.arguments['ts_event'], bound.arguments['ts_init'])
                    return obj
                wrapper._indicator_observer_wrapper = True
                self._originals[cls] = original
                cls.__new__ = staticmethod(wrapper)
            topics = []
            for cls, axis, values in specs:
                for value in values:
                    metadata = {axis: value} if axis is not None else None
                    topic = 'data.' + DataType(cls, metadata=metadata).topic
                    def handler(payload, topic=topic, cls=cls):
                        if type(payload) is not cls:
                            raise TypeError('unexpected payload class on indicator topic')
                        entry = self._captured.get(id(payload))
                        if entry is None or entry[0]() is not payload:
                            raise ValueError('snapshot constructor was not observed')
                        encoded = _encode((cls.__module__, cls.__qualname__, entry[1], entry[2], vars(payload)))
                        self._hash.update(_frame(b'p', _encode(topic) + encoded))
                        self._events.append((topic, encoded))
                    bus.subscribe(topic=topic, handler=handler)
                    self._handlers.append((topic, handler))
                    topics.append(topic)
            self.topics = tuple(topics)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self._closed:
            return
        self._closed = True
        for topic, handler in self._handlers:
            self._bus.unsubscribe(topic=topic, handler=handler)
        for cls, original in self._originals.items():
            cls.__new__ = staticmethod(original)
        self._captured.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def report(self):
        return {'total': len(self._events), 'sha256': self._hash.hexdigest(),
                'events': tuple(self._events), 'public_timestamp_accessors': 'not demonstrated'}


def attach(bus, *, expanded=False):
    if type(expanded) is not bool:
        raise TypeError('expanded must be bool')
    return _Observer(bus, expanded=expanded)
