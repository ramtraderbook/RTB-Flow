"""OHLCV actor backed by the pinned native indicator engine."""
from nautilus_trader.model.data import DataType

from backend_nautilus.indicators.base_accumulator_actor import INSTRUMENT_ID_STR, _bar_type_to_tf
from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor, OHLCVSnapshot
from backend_nautilus.native.engine_native import load_native

NATIVE_ENGINE_SHA256 = "d9ceaef68eeb22e33bc9d4904acf98ee320246715c09ab6ea536800524c8cce0"


class NativeEngineActor(OHLCVActor):
    """Use the same subscriptions and published data as OHLCVActor."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        del self._ohlcv_calc
        self._engine = load_native(NATIVE_ENGINE_SHA256).IndicatorEngine()
        self._keys = self._engine.key_table()

    def on_start(self):
        super().on_start()

    def _apply(self, writes):
        for key_id, value in writes:
            self._registry.set(self._keys[key_id], value)

    def on_trade_tick(self, tick):
        self._apply(self._engine.on_trade(tick.ts_event, float(tick.price), float(tick.size), False))
        for tf, length in zip(self._tfs, self._engine.history_lengths()):
            self._history_len[tf] = length

    def on_bar(self, bar):
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return
        self._apply(self._engine.on_bar(tf, bar.ts_event, float(bar.open), float(bar.high), float(bar.low), float(bar.close), float(bar.volume)))
        closed = self._engine.on_period_close(tf)
        if closed is not None:
            snapshot = OHLCVSnapshot(instrument_id=INSTRUMENT_ID_STR, timeframe=tf,
                                     ts_event=bar.ts_event, ts_init=bar.ts_init, bar_dict=closed)
            self.publish_data(DataType(OHLCVSnapshot, metadata={"tf": tf}), snapshot)

    def get_history(self, tf):
        return self._engine.get_history(tf)

    def on_period_close(self, tf):
        return self._engine.on_period_close(tf)
