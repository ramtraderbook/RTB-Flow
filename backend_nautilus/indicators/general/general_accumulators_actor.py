"""GeneralAccumulatorsActor — wraps VolumeAnalyzer + TradeActivityAnalyzer.

Critical invariants:
- I-2: Volume.update_bar() MUST run BEFORE TradeActivity.update_bar() in on_bar.
  TradeActivity reads volume_percentile from VolumeAnalyzer's output (in-process).
- vol_divergence: VolumeAnalyzer computes percentile first, then TradeActivity
  reads it for divergence classification (WHALE/RETAIL/NEUTRAL).

Published keys (55 + 45 = 100 flat keys):
- VolumeAnalyzer: 11 keys × 5 TFs = 55
- TradeActivityAnalyzer: 9 keys × 5 TFs = 45

Warmup volume from klines and trade counts from aggTrade parquet.
No daily reset (these are rolling-window accumulators with their own lookback).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import Bar, TradeTick, DataType
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
    _make_bar_type,
    _bar_type_to_tf,
)
from backend_nautilus.indicators.general.volume_analyzer import VolumeAnalyzer
from backend_nautilus.indicators.general.trade_activity import TradeActivityAnalyzer
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------

class VolumeSnapshot(NautilusData):
    """Snapshot of VolumeAnalyzer state for one TF at bar close."""

    def __new__(cls, instrument_id: str, timeframe: str, ts_event: int, ts_init: int, indicators: dict) -> "VolumeSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.timeframe = timeframe
        instance.indicators = indicators
        return instance

    def __repr__(self) -> str:
        return f"VolumeSnapshot(tf={self.timeframe}, ts_event={self.ts_event})"


class TradesSnapshot(NautilusData):
    """Snapshot of TradeActivityAnalyzer state for one TF at bar close."""

    def __new__(cls, instrument_id: str, timeframe: str, ts_event: int, ts_init: int, indicators: dict) -> "TradesSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.timeframe = timeframe
        instance.indicators = indicators
        return instance

    def __repr__(self) -> str:
        return f"TradesSnapshot(tf={self.timeframe}, ts_event={self.ts_event})"


# ---------------------------------------------------------------------------
# GeneralAccumulatorsActor
# ---------------------------------------------------------------------------

class GeneralAccumulatorsActor(BaseAccumulatorActor):
    """Wraps VolumeAnalyzer + TradeActivityAnalyzer.

    Lifecycle:
    - on_start: subscribe TradeTick + 5 BarTypes, warmup.
    - on_trade_tick: increment per-TF trade counter.
    - on_bar: Volume.update_bar() FIRST → get percentile → TradeActivity.update_bar()
               → publish both snapshots.
    - Warmup: resample klines to each TF, seed volume history + trade count history.
    """

    WARMUP_MAX_BARS_BY_TF = {
        "5m": 912,
        "15m": 1488,
        "1h": 408,
        "4h": 228,
        "1D": 138,
    }

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths): derivado de la raiz del repo (no
        # hardcodeado al clon de un desarrollador especifico) — general ->
        # indicators -> backend_nautilus -> repo. Siempre sobreescrito por
        # los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        strict_warmup: bool = False,
        replay_start_ms: int | None = None,
    ) -> None:
        super().__init__(
            registry=registry,
            data_dir=data_dir,
            strict_warmup=strict_warmup,
            tfs=list(TIMEFRAMES.keys()),
            enable_daily_reset=False,  # no daily reset for general accumulators
        )
        self._volume = VolumeAnalyzer()
        self._trades = TradeActivityAnalyzer()

        # Per-TF trade counter for current bar
        self._trade_count: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}

        # Lookahead guard (G-A-001): seeding MUST be bounded to the replay
        # window, never to "all klines on disk" (future data past sim-start).
        self._replay_start_ms = replay_start_ms
        self._seeded = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._setup_bar_types()
        self._subscribe_all()
        self._seed_all(self._replay_start_ms)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Increment per-TF trade counter for current bar
        for tf in TIMEFRAMES:
            self._trade_count[tf] += 1

    # ------------------------------------------------------------------
    # Bar handler (I-2: Volume FIRST, then TradeActivity)
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = self._tf_from_bar(bar)
        if tf is None:
            return

        bar_volume = float(bar.volume)

        # --- STEP 1: Volume (I-2 — must run FIRST) ---
        vol_indicators = self._volume.update_bar(tf, bar_volume)

        # Publish Volume keys to registry
        for key, val in vol_indicators.items():
            self._registry.set(key, val)

        # Get volume percentile for divergence (in-process, same on_bar call)
        volume_percentile = vol_indicators.get(f"volume_{tf}_percentile")

        # --- STEP 2: TradeActivity (reads volume_percentile from step 1) ---
        trade_count = self._trade_count[tf]
        self._trade_count[tf] = 0  # reset for next bar

        trades_indicators = self._trades.update_bar(tf, trade_count, volume_percentile=volume_percentile)

        # Publish TradeActivity keys to registry
        for key, val in trades_indicators.items():
            self._registry.set(key, val)

        # Publish TWO snapshots (design: separate message bus types)
        vol_snapshot = VolumeSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            timeframe=tf,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            indicators=vol_indicators,
        )
        trades_snapshot = TradesSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            timeframe=tf,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            indicators=trades_indicators,
        )

        vol_dt = DataType(VolumeSnapshot, metadata={"tf": tf})
        self.publish_data(vol_dt, vol_snapshot)

        trades_dt = DataType(TradesSnapshot, metadata={"tf": tf})
        self.publish_data(trades_dt, trades_snapshot)

    # ------------------------------------------------------------------
    # Warmup from klines parquet
    # ------------------------------------------------------------------

    def _seed_all(self, replay_start_ms: int | None = None) -> None:
        """Seed volume from klines and trade counts independently from aggTrades.

        Idempotent (G-A-001): if both the constructor caller and on_start
        invoke this, only the first call actually seeds — prevents double
        seeding regardless of call ordering.
        """
        if self._seeded:
            return
        df = self._load_klines_df(replay_start_ms)
        if df is not None and replay_start_ms is not None:
            df = df[df["open_time"] + 60_000 <= replay_start_ms]
        counts = self._load_aggtrade_counts(replay_start_ms)
        for tf in self._tfs:
            volume_seed_percentile = None
            if df is not None:
                rows = self._resample_klines(df, tf, sum_cols=["volume"], end_ms=replay_start_ms)
                klines = [{"volume": r.get("volume", 0.0)} for r in rows]
                if klines:
                    vol_indicators = self._volume.seed_from_klines(tf, klines)
                    for key, val in vol_indicators.items():
                        self._registry.set(key, val)
                    volume_seed_percentile = vol_indicators.get(f"volume_{tf}_percentile")
            trade_indicators = self._trades.seed_from_klines(
                tf, counts.get(tf, []), volume_percentile=volume_seed_percentile
            )
            for key, val in trade_indicators.items():
                self._registry.set(key, val)
            self._is_warmed_up[tf] = True
        self._seeded = True

    def _load_aggtrade_counts(self, replay_start_ms: int | None) -> dict[str, list[dict]]:
        """Count closed bars, using row metadata for validated complete days."""
        result = {tf: [] for tf in self._tfs}
        if replay_start_ms is None:
            return result
        day_ms = 86_400_000
        start_day = replay_start_ms // day_ms * day_ms
        folder = self._data_dir / "btcusdt" / "aggTrades"
        for day in range(start_day - 138 * day_ms, start_day + 1, day_ms):
            path = folder / (datetime.fromtimestamp(day / 1000, timezone.utc).strftime("%Y-%m-%d") + ".parquet")
            if not path.is_file() or day >= replay_start_ms:
                continue
            try:
                parquet = pq.ParquetFile(path)
                full_day = day + day_ms <= replay_start_ms
                # The replay filters timestamps, so metadata is valid only when
                # row-group statistics prove every row belongs to this UTC day.
                col = parquet.schema_arrow.get_field_index("timestamp")
                valid = col >= 0 and all(
                    (s := parquet.metadata.row_group(i).column(col).statistics) is not None
                    and s.has_min_max and s.null_count == 0
                    and day <= s.min <= s.max < day + day_ms
                    for i in range(parquet.metadata.num_row_groups)
                )
                intraday = [tf for tf in self._tfs if tf != "1D" and
                            day + day_ms > replay_start_ms - self.WARMUP_MAX_BARS_BY_TF[tf] * TIMEFRAMES[tf] * 1000]
                need_rows = bool(intraday) or (full_day and not valid)
                timestamps = None
                if need_rows:
                    timestamps = pq.read_table(path, columns=["timestamp"], filters=[
                        ("timestamp", ">=", day), ("timestamp", "<", min(day + day_ms, replay_start_ms))
                    ]).column("timestamp").to_pandas()
                if full_day and "1D" in result:
                    count = parquet.metadata.num_rows if valid else len(timestamps)
                    if count:
                        result["1D"].append({"num_trades": count})
                if timestamps is not None:
                    for tf in intraday:
                        period = TIMEFRAMES[tf] * 1000
                        earliest = (replay_start_ms // period - self.WARMUP_MAX_BARS_BY_TF[tf]) * period
                        grouped = (timestamps // period * period).value_counts().sort_index()
                        result[tf].extend({"num_trades": int(count)} for opened, count in grouped.items()
                                          if earliest <= opened and opened + period <= replay_start_ms)
            except (OSError, ValueError, pa.ArrowException) as exc:
                # Unreadable/corrupt file: skip the day (shorter honest history), never abort start.
                logger.warning("trade-count seed: skipping unreadable aggTrades %s (%s)", path.name, exc)
        return result
