"""CVDActor — NautilusTrader Actor that wraps CVDCalculator.

Fase 1 pilot: ports the CVD indicator from master to Nautilus Actor,
proving parity and performance targets.

Fase 2 Lote 1 update:
- Inherits BaseAccumulatorActor for shared warmup/bar-type scaffolding.
- Adds publish_data(CVDSnapshot) call on every bar close (FR-CF-1).
- data_dir injected via BaseAccumulatorActor.__init__ (FR-CF-2).

Design:
- CVDCalculator is the single source of truth (copied verbatim from master).
- CVDActor is a thin glue: subscribe, convert tick, call calculator, publish snapshot.
- RegistryAdapter holds the flat key-value output for downstream consumers.
- Warmup reads Binance klines parquet directly (Nautilus Bar lacks taker_buy_base_vol).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick, DataType, CustomData
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
    _make_bar_type,
    _bar_type_to_tf,
    INSTRUMENT_ID_STR,
)
from backend_nautilus.indicators.orderflow.cvd import CVDCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Re-export helpers for test compatibility
# ---------------------------------------------------------------------------

_TF_TO_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m":  (5,  BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h":  (1,  BarAggregation.HOUR),
    "4h":  (4,  BarAggregation.HOUR),
    "1D":  (1,  BarAggregation.DAY),
}


# ---------------------------------------------------------------------------
# CVDSnapshot — lightweight payload published on each bar close
# ---------------------------------------------------------------------------

class CVDSnapshot(NautilusData):
    """Snapshot of CVD state for one timeframe at bar close.

    Inherits from NautilusData so it can be published via Actor.publish_data
    and stored in RegistryAdapter.
    """

    def __new__(
        cls,
        instrument_id: str,
        timeframe: str,
        ts_event: int,
        ts_init: int,
        cvd: float,
        cvd_change: float,
        cvd_direction: str,
        cvd_divergence: "str | None",
        cvd_divergence_bars_ago: int,
        cvd_divergence_strength: "str | None",
        cvd_history: list,
    ) -> "CVDSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.timeframe = timeframe
        instance.cvd = cvd
        instance.cvd_change = cvd_change
        instance.cvd_direction = cvd_direction
        instance.cvd_divergence = cvd_divergence
        instance.cvd_divergence_bars_ago = cvd_divergence_bars_ago
        instance.cvd_divergence_strength = cvd_divergence_strength
        instance.cvd_history = cvd_history
        return instance

    def __repr__(self) -> str:
        return (
            f"CVDSnapshot(tf={self.timeframe}, cvd={self.cvd:.4f}, "
            f"ts_event={self.ts_event})"
        )


# ---------------------------------------------------------------------------
# CVDActor
# ---------------------------------------------------------------------------

class CVDActor(BaseAccumulatorActor):
    """Thin glue between NautilusTrader and CVDCalculator.

    Lifecycle:
    - on_start: subscribe TradeTick + 5 BarTypes, schedule reset timers,
                trigger warmup.
    - on_trade_tick: convert tick to legacy dict, feed to CVDCalculator.
    - on_bar: identify TF, call close_period, build+publish CVDSnapshot.
    - Timer callbacks: reset_daily/weekly/quarterly on UTC schedule.
    - _seed_from_parquet: warmup from klines parquet (graceful on miss).
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        data_dir: str | Path = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/data",
        strict_warmup: bool = False,
    ) -> None:
        super().__init__(
            registry=registry,
            data_dir=data_dir,
            strict_warmup=strict_warmup,
            tfs=list(TIMEFRAMES.keys()),
            enable_daily_reset=False,  # CVD manages its own timers (daily/weekly/quarterly)
        )

        self._cvd_calc = CVDCalculator()

        # Day-crossing fallback — date of last processed tick (UTC)
        self._last_date: datetime | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        # Build bar types and subscribe (via base helpers)
        self._setup_bar_types()
        self._subscribe_all()

        # Schedule CVD-specific resets (daily/weekly/quarterly)
        self._schedule_resets()

        # Warmup from parquet (graceful — does not raise)
        self._seed_all_from_parquet()

    def _schedule_resets(self) -> None:
        """Schedule periodic reset timers.

        Daily  (00:00 UTC): resets 5m + 15m CVD.
        Weekly (Mon 00:00 UTC): resets 1h CVD.
        Quarterly (Jan/Apr/Jul/Oct 00:00 UTC): resets 4h + 1D CVD.

        In backtest (TestClock), timers fire when clock advances past the
        trigger time. In live, set_timer fires on wall clock.
        """
        self.clock.set_timer(
            name="cvd_daily_reset",
            interval=timedelta(days=1),
            callback=self._on_daily_reset_timer,
        )
        self.clock.set_timer(
            name="cvd_weekly_reset",
            interval=timedelta(weeks=1),
            callback=self._on_weekly_reset_timer,
        )
        # Quarterly: approximate with 91-day interval (design note: exact dates
        # are not critical for Fase 1 backtest — TimeEvents are deterministic)
        self.clock.set_timer(
            name="cvd_quarterly_reset",
            interval=timedelta(days=91),
            callback=self._on_quarterly_reset_timer,
        )

    # ------------------------------------------------------------------
    # Timer callbacks
    # ------------------------------------------------------------------

    def _on_daily_reset_timer(self, event) -> None:
        self._cvd_calc.reset_daily()
        # Update last_date to the event time (UTC date)
        event_dt = datetime.fromtimestamp(event.ts_event / 1e9, tz=timezone.utc)
        self._last_date = event_dt.date()
        logger.debug("CVD daily reset fired: 5m + 15m")

    def _on_weekly_reset_timer(self, event) -> None:
        self._cvd_calc.reset_weekly()
        logger.debug("CVD weekly reset fired: 1h")

    def _on_quarterly_reset_timer(self, event) -> None:
        self._cvd_calc.reset_quarterly()
        logger.debug("CVD quarterly reset fired: 4h + 1D")

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Day-crossing fallback for daily reset (safety net)
        tick_dt = datetime.fromtimestamp(tick.ts_event / 1e9, tz=timezone.utc)
        tick_date = tick_dt.date()
        if self._last_date is not None and tick_date > self._last_date:
            self._cvd_calc.reset_daily()
            logger.debug("CVD daily reset via day-crossing fallback (date changed)")
        self._last_date = tick_date

        # Convert Nautilus TradeTick to legacy dict
        # AggressorSide.SELLER means buyer is maker -> is_buyer_maker=True -> delta -qty
        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade_dict = {
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
            "timestamp_ms": tick.ts_event // 1_000_000,
        }
        self._cvd_calc.add_trade(trade_dict)

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        # Derive period_start_ms: bar.ts_event is bar close (ns), offset by TF duration
        bar_close_ms = bar.ts_event // 1_000_000
        period_start_ms = bar_close_ms - TIMEFRAMES[tf] * 1000
        period_start_s = period_start_ms / 1000.0

        # Close the period in the calculator
        self._cvd_calc.close_period(tf, period_start_s)

        # Build snapshot from calculator state
        # get_all_indicators returns cvd_history_{tf} as hist[-50:] (matching master)
        all_ind = self._cvd_calc.get_all_indicators(tf)

        snapshot = CVDSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            timeframe=tf,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            cvd=self._cvd_calc._cvd[tf],
            cvd_change=all_ind[f"cvd_change_{tf}"],
            cvd_direction=all_ind[f"cvd_direction_{tf}"],
            cvd_divergence=all_ind[f"cvd_divergence_{tf}"],
            cvd_divergence_bars_ago=all_ind[f"cvd_divergence_{tf}_bars_ago"],
            cvd_divergence_strength=all_ind[f"cvd_divergence_{tf}_strength"],
            cvd_history=all_ind[f"cvd_history_{tf}"],  # already sliced to [-50:] by master
        )

        # Publish to registry (flat keys)
        self._registry.set_snapshot(tf, snapshot)

        # Publish snapshot on message bus (FR-CF-1)
        data_type = DataType(CVDSnapshot, metadata={"tf": tf})
        self.publish_data(data_type, snapshot)

    # ------------------------------------------------------------------
    # Warmup from Binance klines parquet
    # ------------------------------------------------------------------

    def _seed_all_from_parquet(self) -> None:
        """Seed CVDCalculator from klines parquet for all TFs.

        Klines parquet columns: open_time, open, high, low, close, volume,
        close_time, quote_volume, trades, taker_buy_volume, taker_buy_quote_volume.

        Graceful on missing file: log WARNING, zero-init, mark warmed_up=True.
        """
        klines_dir = self._data_dir / "btcusdt" / "klines_1m"
        files = sorted(klines_dir.glob("*.parquet")) if klines_dir.exists() else []

        if not files:
            logger.warning(
                "CVD warmup: no klines_1m parquet files found in %s. "
                "Starting with zero CVD (graceful).", klines_dir
            )
            for tf in TIMEFRAMES:
                self._is_warmed_up[tf] = True
            return

        # Load all klines into one DataFrame
        try:
            df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
            df = df.sort_values("open_time").reset_index(drop=True)
        except Exception as exc:
            logger.warning("CVD warmup: failed to load klines parquet: %s. Zero-init.", exc)
            for tf in TIMEFRAMES:
                self._is_warmed_up[tf] = True
            return

        for tf in TIMEFRAMES:
            self._seed_tf_from_df(tf, df)
            self._is_warmed_up[tf] = True

    def _seed_tf_from_df(self, tf: str, df: pd.DataFrame) -> None:
        """Resample 1m klines to target TF and seed CVD.

        The klines parquet uses 'taker_buy_volume' (base asset).
        Master uses 'taker_buy_base_vol' internally — same concept.
        """
        tf_seconds = TIMEFRAMES[tf]

        # Group 1m bars into TF bars by aligning open_time to TF boundary
        df = df.copy()
        df["tf_open_time"] = (df["open_time"] // (tf_seconds * 1000)) * (tf_seconds * 1000)

        grouped = df.groupby("tf_open_time", sort=True).agg(
            volume=("volume", "sum"),
            taker_buy_volume=("taker_buy_volume", "sum"),
            close=("close", "last"),
            open_time=("open_time", "first"),
        )

        # Build klines list in the format CVDCalculator.seed_from_klines expects
        klines = []
        for _, row in grouped.iterrows():
            klines.append({
                "taker_buy_base_vol": float(row["taker_buy_volume"]),
                "volume": float(row["volume"]),
                "close": float(row["close"]),
                "timestamp": float(row["open_time"]),
            })

        if not klines:
            logger.warning("CVD warmup: no klines for TF=%s after resampling.", tf)
            return

        self._cvd_calc.seed_from_klines(tf, klines)
        logger.info(
            "CVD warmup TF=%s: seeded %d bars, cvd=%.4f",
            tf, len(klines), self._cvd_calc._cvd[tf]
        )
