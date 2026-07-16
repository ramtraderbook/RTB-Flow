"""GeneralAccumulatorsActor — wraps VolumeAnalyzer + TradeActivityAnalyzer.

Critical invariants:
- I-2: Volume.update_bar() MUST run BEFORE TradeActivity.update_bar() in on_bar.
  TradeActivity reads volume_percentile from VolumeAnalyzer's output (in-process).
- vol_divergence: VolumeAnalyzer computes percentile first, then TradeActivity
  reads it for divergence classification (WHALE/RETAIL/NEUTRAL).

Published keys (55 + 45 = 100 flat keys):
- VolumeAnalyzer: 11 keys × 5 TFs = 55
- TradeActivityAnalyzer: 9 keys × 5 TFs = 45

Warmup from klines parquet (volume + num_trades columns resampled to each TF).
No daily reset (these are rolling-window accumulators with their own lookback).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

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
        """Seed VolumeAnalyzer + TradeActivityAnalyzer from klines parquet.

        Idempotent (G-A-001): if both the constructor caller and on_start
        invoke this, only the first call actually seeds — prevents double
        seeding regardless of call ordering.
        """
        if self._seeded:
            return
        df = self._load_klines_df(replay_start_ms)
        if df is None:
            for tf in self._tfs:
                self._is_warmed_up[tf] = True
            self._seeded = True
            return

        for tf in self._tfs:
            rows = self._resample_klines(
                df, tf,
                sum_cols=["volume", "trades"],  # 'trades' = num_trades per 1m bar, sum to TF
            )
            klines = [
                {
                    "volume": r.get("volume", 0.0),
                    "num_trades": int(r.get("trades", 0)),
                }
                for r in rows
            ]
            if klines:
                # B3 fix: the seed indicator dicts used to be DISCARDED —
                # volume_{tf}_*/trades_{tf}_* published None for up to one
                # full TF period after seeding despite seed history already
                # existing (VolumeAnalyzer/TradeActivityAnalyzer both
                # compute+return indicators from the LAST seeded bar). Mirror
                # how on_bar() publishes: capture the returned dicts and set
                # them into the registry immediately.
                vol_seed_indicators = self._volume.seed_from_klines(tf, klines)
                for key, val in vol_seed_indicators.items():
                    self._registry.set(key, val)

                volume_seed_percentile = vol_seed_indicators.get(f"volume_{tf}_percentile")
                trades_seed_indicators = self._trades.seed_from_klines(
                    tf, klines, volume_percentile=volume_seed_percentile
                )
                for key, val in trades_seed_indicators.items():
                    self._registry.set(key, val)

                logger.info(
                    "GeneralAccumulators warmup TF=%s: seeded %d bars (vol + trades)",
                    tf, len(klines),
                )
            self._is_warmed_up[tf] = True
        self._seeded = True
