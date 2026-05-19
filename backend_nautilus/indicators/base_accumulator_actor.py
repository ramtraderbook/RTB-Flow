"""BaseAccumulatorActor — shared scaffolding for NautilusTrader accumulator Actors.

Provides:
- Warmup helpers: resample 1m klines to any TF, seed calculators from parquet.
- Bar-type helpers: build BarType objects and map BarType -> TF string.
- Optional daily reset: subclasses opt in by overriding _on_daily_reset().
- publish_data() call pattern: enforced by design (each Actor calls it on bar close).

This is a MECHANISM base — it does NOT own snapshots, registry keys, or
calculator instances. Each concrete Actor retains full control over those.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pandas as pd

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

logger = logging.getLogger(__name__)

# Canonical timeframe map (seconds per bar)
TIMEFRAMES: dict[str, int] = {
    "5m":  300,
    "15m": 900,
    "1h":  3600,
    "4h":  14400,
    "1D":  86400,
}

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

_TF_TO_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m":  (5,  BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h":  (1,  BarAggregation.HOUR),
    "4h":  (4,  BarAggregation.HOUR),
    "1D":  (1,  BarAggregation.DAY),
}


def _make_bar_type(instrument_id: InstrumentId, tf: str) -> BarType:
    step, agg = _TF_TO_BAR_SPEC[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    return BarType(instrument_id, spec)


def _bar_type_to_tf(bar_type: BarType) -> str | None:
    spec = bar_type.spec
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        if spec.step == step and spec.aggregation == agg:
            return tf
    return None


class BaseAccumulatorActor(Actor):
    """Shared scaffolding for accumulator Actors.

    Lifecycle:
        on_start() → builds bar_types, subscribes to ticks/bars,
                      optionally schedules daily reset, calls _seed_all().
        _seed_all() → template method: subclasses implement it.
        _on_daily_reset() → override to reset calculator state on UTC 00:00.

    Subclasses MUST:
        - Call super().__init__(registry, data_dir, strict_warmup) first.
        - Implement _seed_all() for warmup.
        - Call publish_data(snapshot) on every bar close.
    """

    def __init__(
        self,
        registry: Any,
        data_dir: str | Path = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/data",
        strict_warmup: bool = False,
        tfs: list[str] | None = None,
        enable_daily_reset: bool = False,
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._strict_warmup = strict_warmup
        self._tfs = tfs or list(TIMEFRAMES.keys())
        self._enable_daily_reset = enable_daily_reset

        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}
        self._is_warmed_up: dict[str, bool] = {tf: False for tf in self._tfs}

    # ------------------------------------------------------------------
    # Lifecycle helpers — call from subclass on_start()
    # ------------------------------------------------------------------

    def _setup_bar_types(self) -> None:
        """Build BarType objects for all configured TFs."""
        for tf in self._tfs:
            self._bar_types[tf] = _make_bar_type(self._instrument_id, tf)

    def _subscribe_all(self) -> None:
        """Subscribe to TradeTick and all configured BarTypes."""
        self.subscribe_trade_ticks(self._instrument_id)
        for bar_type in self._bar_types.values():
            self.subscribe_bars(bar_type)

    def _schedule_daily_reset(self) -> None:
        """Schedule daily reset timer (opt-in)."""
        if self._enable_daily_reset:
            from datetime import timedelta
            self.clock.set_timer(
                name=f"{self.__class__.__name__}_daily_reset",
                interval=timedelta(days=1),
                callback=self._handle_daily_reset_timer,
            )

    def _handle_daily_reset_timer(self, event) -> None:
        self._on_daily_reset(event)

    def _on_daily_reset(self, event) -> None:
        """Override to reset calculator state on UTC 00:00."""
        pass

    # ------------------------------------------------------------------
    # Warmup helpers
    # ------------------------------------------------------------------

    def _load_klines_df(self) -> pd.DataFrame | None:
        """Load and sort all 1m klines parquet files from data_dir."""
        klines_dir = self._data_dir / "btcusdt" / "klines_1m"
        files = sorted(klines_dir.glob("*.parquet")) if klines_dir.exists() else []
        if not files:
            logger.warning(
                "%s warmup: no klines_1m parquet files in %s. Starting cold.",
                self.__class__.__name__, klines_dir,
            )
            return None
        try:
            df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
            df = df.sort_values("open_time").reset_index(drop=True)
            return df
        except Exception as exc:
            logger.warning("%s warmup: failed loading klines: %s", self.__class__.__name__, exc)
            return None

    def _resample_klines(
        self,
        df: pd.DataFrame,
        tf: str,
        sum_cols: list[str] | None = None,
        last_cols: list[str] | None = None,
    ) -> list[dict]:
        """Resample 1m klines DataFrame to target TF.

        Args:
            df: 1m klines DataFrame (sorted by open_time).
            tf: Target timeframe key.
            sum_cols: Columns to aggregate with sum (e.g. volume, taker_buy_volume).
            last_cols: Columns to aggregate with last (e.g. close, num_trades uses sum).

        Returns:
            List of dicts, one per resampled bar, oldest first.
        """
        tf_s = TIMEFRAMES[tf]
        df = df.copy()
        df["tf_open_time"] = (df["open_time"] // (tf_s * 1000)) * (tf_s * 1000)

        agg_dict: dict[str, Any] = {"open_time": ("open_time", "first")}
        for col in (sum_cols or []):
            if col in df.columns:
                agg_dict[col] = (col, "sum")
        for col in (last_cols or []):
            if col in df.columns:
                agg_dict[col] = (col, "last")

        grouped = df.groupby("tf_open_time", sort=True).agg(**agg_dict)

        rows = []
        for _, row in grouped.iterrows():
            d: dict[str, Any] = {"open_time": float(row["open_time"])}
            for col in (sum_cols or []):
                if col in grouped.columns:
                    d[col] = float(row[col])
            for col in (last_cols or []):
                if col in grouped.columns:
                    d[col] = row[col]
            rows.append(d)
        return rows

    def _seed_all(self) -> None:
        """Template method: subclasses implement warmup logic."""
        for tf in self._tfs:
            self._is_warmed_up[tf] = True

    # ------------------------------------------------------------------
    # Bar-type helpers exposed to subclasses
    # ------------------------------------------------------------------

    def _tf_from_bar(self, bar: Bar) -> str | None:
        return _bar_type_to_tf(bar.bar_type)
