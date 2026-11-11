"""Nautilus actor for aggTrade-only OrderFlow extras."""
from __future__ import annotations

from pathlib import Path

from nautilus_trader.common.actor import Actor
from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import Bar, BarSpecification, BarType, DataType, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.orderflow.aggtrade_extras import (
    AggTradeOrderFlowExtrasCalculator,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"
_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")
_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m": (5, BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h": (1, BarAggregation.HOUR),
    "4h": (4, BarAggregation.HOUR),
    "1D": (1, BarAggregation.DAY),
}


def _make_bar_type_agg(instrument_id: InstrumentId, tf: str) -> BarType:
    step, agg = _BAR_SPEC[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    return BarType(instrument_id, spec)


def _bar_type_to_tf(bar_type: BarType) -> str | None:
    spec = bar_type.spec
    for tf, (step, agg) in _BAR_SPEC.items():
        if spec.step == step and spec.aggregation == agg:
            return tf
    return None


class AggTradeOrderFlowExtrasSnapshot(NautilusData):
    """Snapshot of aggTrade-only OrderFlow extras."""

    def __new__(
        cls,
        instrument_id: str,
        ts_event: int,
        ts_init: int,
        indicators: dict,
        source: str,
    ) -> "AggTradeOrderFlowExtrasSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.indicators = indicators
        instance.source = source
        return instance

    def __repr__(self) -> str:
        return f"AggTradeOrderFlowExtrasSnapshot(source={self.source}, ts_event={self.ts_event})"


class AggTradeOrderFlowExtrasActor(Actor):
    """Thin Nautilus seam for VPIN, POI, and Unfinished Auctions."""

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths, WU-R2-FIX2): derivado de la raiz del
        # repo (no hardcodeado al clon de un desarrollador especifico) —
        # orderflow -> indicators -> backend_nautilus -> repo. Siempre
        # sobreescrito por los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._calc = AggTradeOrderFlowExtrasCalculator()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}

    def on_start(self) -> None:
        for tf in _ALL_TFS:
            self._bar_types[tf] = _make_bar_type_agg(self._instrument_id, tf)

        self.subscribe_trade_ticks(self._instrument_id)
        for bar_type in self._bar_types.values():
            self.subscribe_bars(bar_type)

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Synthetic close ticks are injected only to let Nautilus match a
        # reduce-only native smoke close. They are execution plumbing, not market
        # flow data, and can arrive after bar actors advanced their active
        # periods. Do not feed them into AggTradeOrderFlowExtrasCalculator.
        if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
            return

        before_count = self._calc.get_vpin_snapshot()["vpin_bucket_count"]
        trade_dict = {
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": tick.aggressor_side == AggressorSide.SELLER,
            "timestamp": tick.ts_event // 1_000_000,
        }
        self._calc.add_trade(trade_dict)
        after_snapshot = self._calc.get_vpin_snapshot()
        if after_snapshot["vpin_bucket_count"] > before_count:
            self._publish(after_snapshot, tick.ts_event, tick.ts_init, source="vpin")

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return
        all_indicators = self._calc.close_period(tf)
        tf_keys = {
            key: value
            for key, value in all_indicators.items()
            if key.endswith(f"_{tf}")
        }
        self._publish(tf_keys, bar.ts_event, bar.ts_init, source=tf)

    def _publish(self, indicators: dict, ts_event: int, ts_init: int, *, source: str) -> None:
        for key, value in indicators.items():
            self._registry.set(key, value)

        snapshot = AggTradeOrderFlowExtrasSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            ts_event=ts_event,
            ts_init=ts_init,
            indicators=indicators,
            source=source,
        )
        data_type = DataType(AggTradeOrderFlowExtrasSnapshot, metadata={"source": source})
        self.publish_data(data_type, snapshot)
